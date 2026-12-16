"""Build indexed SQLite snapshots and select them by GTFS service date."""

import csv
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import unicodedata
import uuid
import zipfile
from collections import Counter, defaultdict
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from threading import RLock
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .alerts import select_alerts
from .transport import transport_mode

TZ = ZoneInfo("Europe/Prague")
SCHEMA_VERSION = 3
STOP_GROUP_PREFIX = "hub-station-"
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
HISTORY_PATTERN = "schedule-history-*.sqlite3"
PREVIOUS_DEPARTURES_SECONDS = 86400
DEPARTURE_LOOKBACK_SECONDS = 7200


def folded(value):
    return "".join(c for c in unicodedata.normalize("NFKD", value.casefold()) if not unicodedata.combining(c))


def normalize_stop(value):
    match = re.fullmatch(r"([A-Za-z]+)0*(\d+)([A-Za-z]+)0*(\d+)", value or "")
    return f"{match[1]}{int(match[2])}{match[3]}{int(match[4])}" if match else value


def seconds(value):
    h, m, s = map(int, value.split(":"))
    if not 0 <= h <= 71 or not 0 <= m < 60 or not 0 <= s < 60:
        raise ValueError("Neplatný čas GTFS")
    return h * 3600 + m * 60 + s


def service_epoch(day, tz=TZ):
    # GTFS defines the time origin as local noon minus 12 elapsed hours (also on DST days).
    return datetime.combine(day, time(12), tz).timestamp() - 12 * 3600


def iso(epoch, tz=TZ):
    return datetime.fromtimestamp(epoch, tz).isoformat(timespec="seconds")


SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE stops (id TEXT PRIMARY KEY, name TEXT, search TEXT, lat REAL, lon REAL,
 parent TEXT, platform TEXT, kind INTEGER, normalized TEXT);
CREATE TABLE routes (id TEXT PRIMARY KEY, line TEXT, name TEXT, type INTEGER);
CREATE TABLE trips (id TEXT PRIMARY KEY, route_id TEXT, service_id TEXT, headsign TEXT,
 direction TEXT, wheelchair INTEGER, bikes INTEGER);
CREATE TABLE times (trip_id TEXT, stop_id TEXT, seq INTEGER, arrival INTEGER, departure INTEGER,
 pickup INTEGER, stop_headsign TEXT, PRIMARY KEY(trip_id, seq));
CREATE TABLE calendar (service_id TEXT PRIMARY KEY, days TEXT, start TEXT, end TEXT);
CREATE TABLE exceptions (service_id TEXT, day TEXT, type INTEGER, PRIMARY KEY(service_id, day));
"""


@dataclass(frozen=True)
class ScheduleSnapshot:
    path: Path
    db: sqlite3.Connection
    meta: dict


class Timetable:
    def __init__(self, directory, tz=TZ, *, group_by_stop_code=False):
        self.tz = tz
        self.group_by_stop_code = group_by_stop_code
        self._needs_reimport = False
        self._lock = RLock()
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "schedule.sqlite3"
        if self.path.exists():
            try:
                with closing(self.open_database(self.path)) as db:
                    row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                    version = json.loads(row[0]) if row else None
                    if version not in (2, SCHEMA_VERSION):
                        raise ValueError("Nepodporovaný formát uloženého jízdního řádu")
                    # Rebuild the version-2 cache through the normal atomic GTFS import.
                    self._needs_reimport = version != SCHEMA_VERSION
            except (sqlite3.DatabaseError, json.JSONDecodeError) as exc:
                raise ValueError("Neplatný formát uloženého jízdního řádu") from exc

    @property
    def ready(self):
        return self.path.exists() and not self._needs_reimport

    @staticmethod
    def open_database(path):
        # Published snapshots are immutable. Open readers can finish even after a rename or unlink.
        db = sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def read_metadata(db):
        return {r["key"]: json.loads(r["value"]) for r in db.execute("SELECT * FROM meta")}

    @contextmanager
    def snapshots(self):
        with ExitStack() as stack:
            with self._lock:
                if not self.ready:
                    raise RuntimeError("Jízdní řády se připravují")
                snapshots = []
                for path in (*self.directory.glob(HISTORY_PATTERN), self.path):
                    db = stack.enter_context(closing(self.open_database(path)))
                    snapshots.append(ScheduleSnapshot(path, db, self.read_metadata(db)))
                snapshots.sort(key=lambda s: (s.meta["valid_from"] or "", s.meta["imported_at"],
                                              s.path == self.path))
            yield snapshots

    @staticmethod
    def snapshot_for_day(snapshots, day):
        day_key = day.strftime("%Y%m%d")
        # The earliest snapshot still provides a catalogue before service starts.
        return next((s for s in reversed(snapshots) if (s.meta["valid_from"] or "") <= day_key),
                    snapshots[0])

    @contextmanager
    def connect(self, day=None):
        with self.snapshots() as snapshots:
            yield self.snapshot_for_day(snapshots, day or datetime.now(self.tz).date()).db

    def metadata(self, day=None):
        with self._lock:
            if not self.ready:
                return {}
            if day is None:
                with closing(self.open_database(self.path)) as db:
                    return self.read_metadata(db)
        with self.snapshots() as snapshots:
            return self.snapshot_for_day(snapshots, day).meta

    def download_identity(self):
        meta = self.metadata()
        if meta.get("group_by_stop_code", False) == self.group_by_stop_code:
            return meta.get("sha256")
        return None

    def prune_history(self, now=None):
        now = now or datetime.now(self.tz)
        with self._lock:
            if not self.ready:
                return
            with self.snapshots() as snapshots:
                # Remove the expired prefix so older snapshots cannot take over a removed interval.
                for old, successor in zip(snapshots, snapshots[1:]):
                    if old.path == self.path:
                        break
                    start, end = old.meta["valid_from"], old.meta["valid_to"]
                    switch = successor.meta["valid_from"]
                    if start != switch:
                        last_day = date.fromisoformat(switch) - timedelta(days=1)
                        if end:
                            last_day = min(last_day, date.fromisoformat(end))
                        keep_until = (service_epoch(last_day, self.tz) + old.meta["max_time"]
                                      + PREVIOUS_DEPARTURES_SECONDS + DEPARTURE_LOOKBACK_SECONDS)
                        if now.timestamp() <= keep_until:
                            break
                    old.path.unlink(missing_ok=True)

    @staticmethod
    def group_stops(db, stops):
        # These sources use one stop_code for all platforms of a stop, unlike GTFS in general.
        groups = defaultdict(list)
        for stop in stops:
            if code := (stop.get("stop_code") or "").strip():
                groups[code].append(stop)

        for code, members in groups.items():
            if len(members) < 2 or any(
                stop.get("parent_station") or int(stop.get("location_type") or 0) != 0 for stop in members
            ):
                continue
            group_id = STOP_GROUP_PREFIX + quote(code, safe="")
            names = Counter(stop["stop_name"].strip() for stop in members)
            name = min(names, key=lambda n: (-names[n], -len(n), n))
            lat = sum(float(stop["stop_lat"]) for stop in members) / len(members)
            lon = sum(float(stop["stop_lon"]) for stop in members) / len(members)
            inserted = db.execute(
                "INSERT OR IGNORE INTO stops VALUES (?,?,?,?,?,?,?,?,?)",
                (group_id, name, folded(name), lat, lon, "", "", 1, group_id),
            )
            if inserted.rowcount:
                db.executemany("UPDATE stops SET parent=? WHERE id=?",
                               ((group_id, stop["stop_id"]) for stop in members))

    def import_zip(self, archive):
        digest = hashlib.sha256(Path(archive).read_bytes()).hexdigest()
        if self.download_identity() == digest:
            return False
        stage = self.directory / f"schedule-{uuid.uuid4().hex}.tmp"
        try:
            with zipfile.ZipFile(archive) as z, closing(sqlite3.connect(stage)) as db:
                if sum(i.file_size for i in z.infolist()) > 1024 * 1024 * 1024:
                    raise ValueError("GTFS archiv je příliš velký")
                names = set(z.namelist())
                required = {"stops.txt", "routes.txt", "trips.txt", "stop_times.txt", "agency.txt"}
                if not required <= names or not {"calendar.txt", "calendar_dates.txt"} & names:
                    raise ValueError("GTFS neobsahuje povinné soubory")

                def rows(name):
                    if name in names:
                        with z.open(name) as f:
                            yield from csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"))

                if next(rows("frequencies.txt"), None) is not None:
                    raise ValueError("Intervalové jízdní řády nejsou v této verzi podporovány")
                if {r["agency_timezone"] for r in rows("agency.txt")} != {self.tz.key}:
                    raise ValueError(f"Očekávané časové pásmo GTFS je {self.tz.key}")
                db.executescript(SCHEMA)
                db.executemany(
                    "INSERT INTO stops VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        (
                            r["stop_id"],
                            r["stop_name"],
                            folded(r["stop_name"]),
                            float(r["stop_lat"]),
                            float(r["stop_lon"]),
                            r.get("parent_station", ""),
                            r.get("platform_code", ""),
                            int(r.get("location_type") or 0),
                            normalize_stop(r["stop_id"]),
                        )
                        for r in rows("stops.txt")
                    ),
                )
                db.executemany(
                    "INSERT INTO routes VALUES (?,?,?,?)",
                    (
                        (r["route_id"], r["route_short_name"], r["route_long_name"], int(r["route_type"]))
                        for r in rows("routes.txt")
                    ),
                )
                db.executemany(
                    "INSERT INTO trips VALUES (?,?,?,?,?,?,?)",
                    (
                        (
                            r["trip_id"],
                            r["route_id"],
                            r["service_id"],
                            r.get("trip_headsign", ""),
                            r.get("direction_id", ""),
                            int(r.get("wheelchair_accessible") or 0),
                            int(r.get("bikes_allowed") or 0),
                        )
                        for r in rows("trips.txt")
                    ),
                )
                db.executemany(
                    "INSERT INTO times VALUES (?,?,?,?,?,?,?)",
                    (
                        (
                            r["trip_id"],
                            r["stop_id"],
                            int(r["stop_sequence"]),
                            seconds(r["arrival_time"]),
                            seconds(r["departure_time"]),
                            int(r.get("pickup_type") or 0),
                            r.get("stop_headsign", ""),
                        )
                        for r in rows("stop_times.txt")
                    ),
                )
                db.executemany(
                    "INSERT INTO calendar VALUES (?,?,?,?)",
                    (
                        (r["service_id"], "".join(r[d] for d in WEEKDAYS), r["start_date"], r["end_date"])
                        for r in rows("calendar.txt")
                    ),
                )
                db.executemany(
                    "INSERT INTO exceptions VALUES (?,?,?)",
                    (
                        (r["service_id"], r["date"], int(r["exception_type"]))
                        for r in rows("calendar_dates.txt")
                    ),
                )
                db.executescript("""
                    CREATE INDEX stops_parent ON stops(parent);
                    CREATE INDEX stops_normalized ON stops(normalized);
                    CREATE INDEX times_stop_departure ON times(stop_id, departure);
                    CREATE INDEX exceptions_day ON exceptions(day);
                """)
                counts = {
                    t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                    for t in ("stops", "routes", "trips", "times")
                }
                if not all(counts.values()):
                    raise ValueError("Prázdný jízdní řád")
                if db.execute(
                    "SELECT 1 FROM stops WHERE lat IS NULL OR lon IS NULL "
                    "OR lat NOT BETWEEN -90 AND 90 OR lon NOT BETWEEN -180 AND 180 LIMIT 1"
                ).fetchone():
                    raise ValueError("Neplatné souřadnice zastávky v GTFS")
                for sql in (
                    "SELECT 1 FROM times t LEFT JOIN stops s ON s.id=t.stop_id WHERE s.id IS NULL LIMIT 1",
                    "SELECT 1 FROM times s LEFT JOIN trips t ON t.id=s.trip_id WHERE t.id IS NULL LIMIT 1",
                    "SELECT 1 FROM trips t LEFT JOIN routes r ON r.id=t.route_id WHERE r.id IS NULL LIMIT 1",
                ):
                    if db.execute(sql).fetchone():
                        raise ValueError("Nekonzistentní odkazy v GTFS")
                if self.group_by_stop_code:
                    self.group_stops(db, rows("stops.txt"))
                dates = db.execute(
                    "SELECT MIN(d),MAX(d) FROM (SELECT start d FROM calendar "
                    "UNION ALL SELECT end FROM calendar UNION ALL SELECT day FROM exceptions WHERE type=1)"
                ).fetchone()
                feed_info = next(rows("feed_info.txt"), {})
                valid_from = feed_info.get("feed_start_date") or dates[0]
                valid_to = feed_info.get("feed_end_date") or dates[1]
                try:
                    first_day = date.fromisoformat(valid_from or "")
                    last_day = date.fromisoformat(valid_to or "")
                except ValueError:
                    raise ValueError("GTFS nemá platný rozsah provozních dnů") from None
                if (first_day > last_day or first_day.strftime("%Y%m%d") != valid_from
                        or last_day.strftime("%Y%m%d") != valid_to):
                    raise ValueError("GTFS nemá platný rozsah provozních dnů")
                meta = {
                    "schema_version": SCHEMA_VERSION,
                    "sha256": digest,
                    "imported_at": datetime.now(UTC).isoformat(),
                    "counts": counts,
                    "valid_from": valid_from,
                    "valid_to": valid_to,
                    "max_time": db.execute("SELECT MAX(departure) FROM times").fetchone()[0],
                }
                if self.group_by_stop_code:
                    meta["group_by_stop_code"] = True
                db.executemany("INSERT INTO meta VALUES (?,?)", ((k, json.dumps(v)) for k, v in meta.items()))
                db.commit()
            with self._lock:
                previous = self.metadata()
                if (previous.get("sha256") == digest and
                        previous.get("group_by_stop_code", False) == self.group_by_stop_code):
                    return False
                history = None
                if previous and previous["valid_from"] != valid_from:
                    # Preserve the old inode before publishing the replacement.
                    history = self.directory / f"schedule-history-{uuid.uuid4().hex}.sqlite3"
                    os.link(self.path, history)
                try:
                    os.replace(stage, self.path)
                except OSError:
                    if history is not None:
                        history.unlink(missing_ok=True)
                    raise
                self._needs_reimport = False
            return True
        finally:
            stage.unlink(missing_ok=True)

    @staticmethod
    def stop(db, stop_id):
        r = db.execute("SELECT * FROM stops WHERE id=?", (stop_id,)).fetchone()
        if not r:
            raise KeyError(stop_id)
        return dict(r)

    @staticmethod
    def stop_ids(db, stop_id):
        Timetable.stop(db, stop_id)
        return [stop_id] + [r[0] for r in db.execute("SELECT id FROM stops WHERE parent=?", (stop_id,))]

    def search(self, query, limit=20):
        # Literal substring matching, accent-insensitive, grouping platforms under their parent.
        with self.connect() as db:
            return [
                dict(r)
                for r in db.execute(
                    """
                SELECT s.id, s.name, s.lat, s.lon, s.platform, s.kind,
                       (SELECT COUNT(*) FROM stops p WHERE p.parent=s.id) platforms
                FROM stops s WHERE instr(s.search, ?) > 0 AND (s.parent='' OR s.parent IS NULL)
                ORDER BY CASE WHEN s.search=? THEN 0 WHEN s.kind=1 THEN 1 ELSE 2 END, s.name LIMIT ?
            """,
                    (folded(query), folded(query), limit),
                )
            ]

    def has_trip(self, trip_id):
        with self.snapshots() as snapshots:
            return any(s.db.execute("SELECT 1 FROM trips WHERE id=?", (trip_id,)).fetchone()
                       for s in snapshots)

    def has_map_selection(self, selections):
        with self.snapshots() as snapshots:
            return any(snapshot.db.execute(
                "SELECT 1 FROM trips WHERE route_id=? AND (?='*' OR direction=?) LIMIT 1",
                (s.route_id, s.direction, s.direction),
            ).fetchone() is not None for snapshot in snapshots for s in selections)

    def validate_stop(self, stop_id):
        with self.snapshots() as snapshots:
            if not any(s.db.execute("SELECT 1 FROM stops WHERE id=?", (stop_id,)).fetchone()
                       for s in snapshots):
                raise KeyError(stop_id)

    @staticmethod
    def add_platform_labels(db, stop_id, platforms):
        if all(platform["platform"] for platform in platforms):
            return
        patterns = defaultdict(list)
        for row in db.execute(
            """SELECT st.stop_id, r.line,
                      COALESCE(NULLIF(st.stop_headsign,''),t.headsign) AS destination
               FROM stops s JOIN times st ON st.stop_id=s.id
               JOIN trips t ON t.id=st.trip_id JOIN routes r ON r.id=t.route_id
               WHERE s.parent=? AND s.platform='' AND st.pickup<>1
                 AND EXISTS (SELECT 1 FROM times later WHERE later.trip_id=st.trip_id AND later.seq>st.seq)
               GROUP BY st.stop_id, r.line, destination
               ORDER BY COUNT(*) DESC, r.line, destination""",
            (stop_id,),
        ):
            if row["line"] and row["destination"]:
                patterns[row["stop_id"]].append((row["line"], row["destination"]))

        counts = Counter(pattern for choices in patterns.values() for pattern in choices)
        for platform in platforms:
            choices = patterns.get(platform["id"], [])
            if choices:
                examples = sorted(choices, key=counts.__getitem__)[:2]
                platform["label"] = " · ".join(f"{line} → {destination}" for line, destination in examples)
        labels = Counter(platform.get("label") for platform in platforms)
        for platform in platforms:
            if (label := platform.get("label")) and labels[label] > 1:
                platform["label"] = f"{label} · {platform['id']}"

    def detail(self, stop_id):
        with self.connect() as db:
            stop = self.stop(db, stop_id)
            stop["platforms"] = [
                dict(r)
                for r in db.execute(
                    "SELECT id,name,platform FROM stops WHERE parent=? ORDER BY platform,id", (stop_id,)
                )
            ]
            if self.group_by_stop_code and stop_id.startswith(STOP_GROUP_PREFIX):
                self.add_platform_labels(db, stop_id, stop["platforms"])
            ids = self.stop_ids(db, stop_id)
            marks = ",".join("?" for _ in ids)
            stop["directions"] = [
                r[0]
                for r in db.execute(
                    f"""
                SELECT DISTINCT COALESCE(NULLIF(st.stop_headsign,''),t.headsign) AS destination
                FROM times st JOIN trips t ON t.id=st.trip_id
                WHERE st.stop_id IN ({marks}) AND st.pickup<>1 ORDER BY destination""",
                    ids,
                )
            ]
            stop["lines"] = [
                r[0]
                for r in db.execute(
                    f"""
                SELECT DISTINCT r.line FROM times st JOIN trips t ON t.id=st.trip_id
                JOIN routes r ON r.id=t.route_id WHERE st.stop_id IN ({marks}) ORDER BY r.line""",
                    ids,
                )
            ]
            return stop

    @staticmethod
    def active_services(snapshot, day):
        text = day.strftime("%Y%m%d")
        start, end = snapshot.meta["valid_from"], snapshot.meta["valid_to"]
        if not (start and end and start <= text <= end):
            return set()
        db = snapshot.db
        services = {
            r[0]
            for r in db.execute(
                "SELECT service_id FROM calendar WHERE start<=? AND end>=? AND substr(days,?,1)='1'",
                (text, text, day.weekday() + 1),
            )
        }
        for r in db.execute("SELECT service_id,type FROM exceptions WHERE day=?", (text,)):
            if r[1] == 1:
                services.add(r[0])
            else:
                services.discard(r[0])
        return services

    @staticmethod
    def trip_stops(db, trip_id):
        return [
            dict(r)
            for r in db.execute(
                """
            SELECT st.*,s.name,s.lat,s.lon,s.platform,s.normalized,
                COALESCE(NULLIF(st.stop_headsign,''),t.headsign) AS destination FROM times st
            JOIN trips t ON t.id=st.trip_id
            JOIN stops s ON s.id=st.stop_id WHERE st.trip_id=? ORDER BY st.seq""",
                (trip_id,),
            )
        ]

    def trip(self, trip_id, service_date):
        with self.snapshots() as snapshots:
            snapshot = self.snapshot_for_day(snapshots, service_date)
            db = snapshot.db
            r = db.execute(
                """SELECT t.*,r.line,r.type AS route_type FROM trips t JOIN routes r ON r.id=t.route_id
                              WHERE t.id=?""",
                (trip_id,),
            ).fetchone()
            if not r:
                raise KeyError(trip_id)
            origin = service_epoch(service_date, self.tz)
            return {
                **dict(r),
                "transport_mode": transport_mode(r["route_type"]),
                "wheelchair_accessible": {0: None, 1: True, 2: False}.get(r["wheelchair"]),
                "bikes_allowed": {0: None, 1: True, 2: False}.get(r["bikes"]),
                "service_date": service_date.isoformat(),
                "active": r["service_id"] in self.active_services(snapshot, service_date),
                "stops": [
                    {**s, "scheduled_departure": iso(origin + s["departure"], self.tz)}
                    for s in self.trip_stops(db, trip_id)
                ],
            }

    def board_alerts(self, stop_id, realtime, now, line=None, direction=None):
        snapshot = realtime.snapshot
        stale = not realtime.fresh(snapshot.timestamp, now.timestamp())
        result = {"alerts": [], "alerts_stale": stale,
                  "alerts_updated_at": iso(snapshot.timestamp, self.tz) if snapshot.timestamp else None}
        if stale or not snapshot.alerts:
            return result
        with self.connect(now.astimezone(self.tz).date()) as db:
            try:
                ids = self.stop_ids(db, stop_id)
            except KeyError:
                return result
            marks = ",".join("?" for _ in ids)
            sql = f"""SELECT DISTINCT t.id trip_id,t.route_id,t.direction,r.line,r.type,
                s.id stop_id,s.parent FROM times st JOIN trips t ON t.id=st.trip_id
                JOIN routes r ON r.id=t.route_id JOIN stops s ON s.id=st.stop_id
                WHERE st.stop_id IN ({marks}) AND st.pickup<>1"""
            args = list(ids)
            if line:
                sql += " AND r.line=?"
                args.append(line)
            if direction:
                sql += " AND COALESCE(NULLIF(st.stop_headsign,''),t.headsign)=?"
                args.append(direction)
            contexts = [dict(r) for r in db.execute(sql, args)]
            routes = db.execute("SELECT id,line FROM routes").fetchall()
            result["alerts"] = select_alerts(snapshot.alerts, contexts, routes, now.timestamp())
        return result

    def departures(
        self, stop_id, realtime, now, limit=10, horizon=1440, line=None, direction=None, previous_limit=0
    ):
        timestamp = now.timestamp()
        end = timestamp + horizon * 60
        start = timestamp - (PREVIOUS_DEPARTURES_SECONDS if previous_limit else 0)
        output = []
        trip_cache, stops = {}, {}
        with self.snapshots() as snapshots:
            max_time = max(s.meta["max_time"] for s in snapshots)
            first_day = datetime.fromtimestamp(start, self.tz).date() - timedelta(days=max_time // 86400 + 1)
            last_day = datetime.fromtimestamp(end, self.tz).date()
            today = self.snapshot_for_day(snapshots, now.astimezone(self.tz).date())
            realtime_trips = {k[0] for k in realtime.snapshot.vehicles} | {
                k[0] for k in realtime.snapshot.updates
            }
            for offset in range((last_day - first_day).days + 1):
                day = first_day + timedelta(days=offset)
                snapshot = self.snapshot_for_day(snapshots, day)
                db = snapshot.db
                if snapshot.path not in stops:
                    stop = db.execute("SELECT id,name FROM stops WHERE id=?", (stop_id,)).fetchone()
                    stops[snapshot.path] = (stop, self.stop_ids(db, stop_id) if stop else [])
                stop, ids = stops[snapshot.path]
                active = self.active_services(snapshot, day) if ids else set()
                if not active:
                    continue
                marks = ",".join("?" for _ in ids)
                origin = service_epoch(day, self.tz)
                service_date = day.isoformat()
                # Two-hour lookback retains delayed departures that have already passed in the timetable.
                lo = max(0, int(start - origin - DEPARTURE_LOOKBACK_SECONDS))
                hi = int(end - origin + DEPARTURE_LOOKBACK_SECONDS)
                sql = f"""SELECT st.*, t.service_id,t.direction,t.wheelchair,t.bikes,t.route_id,
                    COALESCE(NULLIF(st.stop_headsign,''),t.headsign) AS destination,
                    r.line,r.type,s.platform,s.name FROM times st
                    JOIN trips t ON t.id=st.trip_id JOIN routes r ON r.id=t.route_id
                    JOIN stops s ON s.id=st.stop_id WHERE st.stop_id IN ({marks})
                    AND st.departure BETWEEN ? AND ? AND st.pickup<>1
                    AND EXISTS (SELECT 1 FROM times later
                        WHERE later.trip_id=st.trip_id AND later.seq>st.seq)"""
                args = ids + [lo, hi]
                if line:
                    sql += " AND r.line=?"
                    args.append(line)
                if direction:
                    sql += " AND COALESCE(NULLIF(st.stop_headsign,''),t.headsign)=?"
                    args.append(direction)
                for row in db.execute(sql, args):
                    if row["service_id"] not in active:
                        continue
                    scheduled = origin + row["departure"]
                    trip_id = row["trip_id"]
                    trip_key = (service_date, trip_id)
                    if trip_key not in trip_cache:
                        trip_cache[trip_key] = (
                            self.trip_stops(db, trip_id) if trip_id in realtime_trips else []
                        )
                    estimate = realtime.estimate(row, day, origin, trip_cache[trip_key], timestamp)
                    effective = estimate.get("estimated_epoch") or scheduled
                    if not start <= effective <= end:
                        continue
                    output.append(
                        {
                            "trip_id": trip_id,
                            "service_date": service_date,
                            "stop_id": row["stop_id"],
                            "stop_sequence": row["seq"],
                            "line": row["line"],
                            "route_type": row["type"],
                            "transport_mode": transport_mode(row["type"]),
                            "destination": row["destination"],
                            "platform": row["platform"],
                            "scheduled_departure": iso(scheduled, self.tz),
                            "estimated_departure": iso(estimate["estimated_epoch"], self.tz)
                            if estimate.get("estimated_epoch")
                            else None,
                            "departure_time": iso(effective, self.tz),
                            "departure_time_display": datetime.fromtimestamp(
                                effective, self.tz
                            ).strftime("%H:%M"),
                            "minutes_until": math.ceil((effective - timestamp) / 60),
                            "delay_seconds": estimate.get("delay_seconds"),
                            "source": estimate.get("source", "schedule"),
                            "realtime_updated_at": iso(estimate["timestamp"], self.tz)
                            if estimate.get("timestamp")
                            else None,
                            "cancelled": estimate.get("cancelled"),
                            "vehicle_id": estimate.get("vehicle_id"),
                            "wheelchair_accessible": {0: None, 1: True, 2: False}.get(row["wheelchair"]),
                            "bikes_allowed": {0: None, 1: True, 2: False}.get(row["bikes"]),
                        }
                    )
            stop = stops[today.path][0]
            if stop is None:
                stop = next((stop for stop, _ in reversed(stops.values()) if stop is not None), None)
            if stop is None:
                raise KeyError(stop_id)
        output.sort(
            key=lambda r: (datetime.fromisoformat(r["departure_time"]).timestamp(), r["line"], r["trip_id"])
        )
        upcoming = [
            r for r in output if datetime.fromisoformat(r["departure_time"]).timestamp() >= timestamp
        ][:limit]
        previous = [
            r for r in output if datetime.fromisoformat(r["departure_time"]).timestamp() < timestamp
        ]
        previous = list(reversed(previous[-previous_limit:])) if previous_limit else []
        # Positions do not imply that a delay estimate is available for this stop.
        for row in upcoming + previous:
            vehicles = realtime.trip_vehicles(
                row["trip_id"],
                trip_cache[(row["service_date"], row["trip_id"])],
                date.fromisoformat(row["service_date"]),
                timestamp,
            )
            row["has_vehicle_position"] = any(v["position"] and not v["stale"] for v in vehicles)
        return {
            "stop": {"id": stop["id"], "name": stop["name"]},
            "generated_at": iso(timestamp, self.tz),
            "timezone": self.tz.key,
            "departures": upcoming,
            "previous_departures": previous,
        }

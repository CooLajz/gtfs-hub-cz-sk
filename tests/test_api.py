import csv
import io
import zipfile
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from google.transit import gtfs_realtime_pb2 as pb

from api.config import SOURCE_DEFINITIONS, Settings, source_settings
from api.gtfs import SCHEMA_VERSION, TZ, Timetable, normalize_stop, seconds, service_epoch
from api.main import create_app
from api.realtime import Realtime, Snapshot

JMK_API = "/api/v1/sources/idsjmk"


def archive(
    path, invalid=False, *, timezone="Europe/Prague", stop_name="Nádraží", frequencies=None,
    stop_headsign="", shared_stop_code_platforms=None, line="501", feed_start=None, stop_rows=None,
):
    files = {
        "agency.txt": [["agency_timezone"], [timezone]],
        "stops.txt": [
            [
                "stop_id",
                "stop_name",
                "stop_lat",
                "stop_lon",
                "parent_station",
                "location_type",
                "platform_code",
            ],
            ["P", stop_name, 49, 16, "", 1, ""],
            ["A", stop_name, 49, 16, "P", 0, "1"],
            ["B", "Náměstí", 49.01, 16.01, "", 0, ""],
            ["C", "Konečná", 49.02, 16.02, "", 0, ""],
        ],
        "routes.txt": [
            ["route_id", "route_short_name", "route_long_name", "route_type"],
            ["R", line, "Test", 3],
        ],
        "trips.txt": [
            [
                "trip_id",
                "route_id",
                "service_id",
                "trip_headsign",
                "direction_id",
                "wheelchair_accessible",
                "bikes_allowed",
            ],
            ["T", "R", "daily", "Konečná", 0, 1, 1],
            ["N", "R", "daily", "Konečná", 0, 2, 0],
        ],
        "stop_times.txt": [
            ["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence", "pickup_type"],
            ["T", "14:00:00", "14:00:00", "A", 1, 0],
            ["T", "14:10:00", "14:10:00", "B", 2, 0],
            ["T", "14:20:00", "14:20:00", "C", 3, 0],
            ["N", "25:05:00", "25:05:00", "A", 1, 0],
            ["N", "25:15:00", "25:15:00", "C", 2, 0],
        ],
        "calendar.txt": [
            [
                "service_id",
                "monday",
                "tuesday",
                "wednesday",
                "thursday",
                "friday",
                "saturday",
                "sunday",
                "start_date",
                "end_date",
            ],
            ["daily", 1, 1, 1, 1, 1, 1, 1, "20260101", "20261231"],
        ],
        "calendar_dates.txt": [["service_id", "date", "exception_type"], ["daily", "20261012", 2]],
    }
    if shared_stop_code_platforms is not None:
        first, second = shared_stop_code_platforms
        files["stops.txt"][0].append("stop_code")
        files["stops.txt"][1:] = [
            ["P", "Původní uzel", 49, 16, "", 1, "", "20"],
            ["D", "Původní uzel", 49, 16, "P", 0, "X", "20"],
            ["A", stop_name, 49, 16, "", 0, first, "93"],
            ["B", stop_name, 49.001, 16, "", 0, second, "93"],
            ["C", "Konečná", 49.02, 16.02, "", 0, "", "5"],
        ]
        files["stop_times.txt"].pop(2)
        files["stop_times.txt"][3][3] = "B"
    if stop_headsign:
        files["stop_times.txt"][0].append("stop_headsign")
        for row in files["stop_times.txt"][1:]:
            row.append(stop_headsign if row[0] == "T" and row[4] == 1 else "")
    if frequencies is not None:
        files["frequencies.txt"] = frequencies
    if feed_start is not None:
        files["feed_info.txt"] = [["feed_start_date", "feed_end_date"], [feed_start, "20261231"]]
    if invalid:
        files.pop("trips.txt")
    if stop_rows:
        files["stops.txt"][1:3] = stop_rows
        for row in files["stop_times.txt"][1:]:
            if row[3] == "A":
                row[3] = next(s[0] for s in stop_rows if s[5] == 0)
    with zipfile.ZipFile(path, "w") as z:
        for name, rows in files.items():
            s = io.StringIO()
            csv.writer(s).writerows(rows)
            z.writestr(name, s.getvalue())
    return path


@pytest.fixture
def timetable(tmp_path):
    result = Timetable(tmp_path / "db")
    result.import_zip(archive(tmp_path / "gtfs.zip"))
    return result


def at(value):
    return datetime.fromisoformat(value).replace(tzinfo=TZ)


def board(timetable, stop="P", now="2026-10-11T13:59:00", rt=None, **kwargs):
    return timetable.departures(stop, rt or Realtime(), at(now), **kwargs)["departures"]


def test_import_and_search(timetable):
    assert timetable.search("nadrazi")[0]["id"] == "P"
    assert timetable.search("%") == []
    assert timetable.detail("P")["platforms"][0]["id"] == "A"
    assert timetable.detail("P")["directions"] == ["Konečná"]


def test_failed_import_preserves_old_snapshot(timetable, tmp_path):
    original = timetable.metadata()["sha256"]
    with pytest.raises(ValueError):
        timetable.import_zip(archive(tmp_path / "invalid.zip", True))
    assert timetable.metadata()["sha256"] == original
    assert board(timetable)[0]["line"] == "501"


def test_same_archive_does_not_replace_snapshot(timetable, tmp_path):
    assert not timetable.import_zip(tmp_path / "gtfs.zip")


def test_future_schedule_preserves_departures_by_service_day(tmp_path, monkeypatch):
    class FixedDatetime(datetime):
        observed = at("2026-10-10T13:59:00")

        @classmethod
        def now(cls, tz=None):
            return cls.observed.astimezone(tz)

    monkeypatch.setattr("api.main.datetime", FixedDatetime)
    settings = Settings(data_dir=tmp_path / "db", download_enabled=False)
    timetable = create_app(settings).state.timetable
    timetable.import_zip(archive(tmp_path / "old.zip"))
    old_identity = timetable.download_identity()

    # Both calendars include the earlier dates. The declared feed start controls the cutover.
    new = archive(tmp_path / "new.zip", line="502", feed_start="20261011")
    assert timetable.import_zip(new)
    new_identity = timetable.download_identity()
    assert new_identity != old_identity
    assert not timetable.import_zip(new)
    with pytest.raises(ValueError):
        timetable.import_zip(archive(tmp_path / "invalid.zip", invalid=True))

    app = create_app(settings)
    timetable = app.state.timetable
    assert timetable.download_identity() == new_identity
    assert timetable.metadata(at("2026-10-10").date())["sha256"] == old_identity
    with TestClient(app) as client:
        status = client.get(f"{JMK_API}/status").json()
        assert status["schedule"]["sha256"] == old_identity
        FixedDatetime.observed = at("2026-10-11T00:59:00")
        status = client.get(f"{JMK_API}/status").json()
        assert status["schedule"]["sha256"] == new_identity
        response = client.get(f"{JMK_API}/stops/P/departures?horizon=900").json()
        assert [(d["trip_id"], d["line"], d["service_date"]) for d in response["departures"]] == [
            ("N", "501", "2026-10-10"),
            ("T", "502", "2026-10-11"),
        ]
        night, _ = response["departures"]
        assert night["scheduled_departure"] == "2026-10-11T01:05:00+02:00"
        detail = client.get(f"{JMK_API}/trips/N?service_date={night['service_date']}").json()
        assert detail["active"] and detail["line"] == night["line"]
    assert board(timetable, now="2026-10-12T13:59:00", horizon=60) == []
    previous = timetable.departures("P", Realtime(), at("2026-10-11T01:06"), previous_limit=1)
    assert previous["previous_departures"][0]["line"] == "501"


def test_future_only_then_importing_an_older_schedule(tmp_path):
    timetable = Timetable(tmp_path / "db")
    timetable.import_zip(archive(tmp_path / "new.zip", line="502", feed_start="20261011"))
    assert board(timetable, now="2026-10-10T13:59:00", horizon=60) == []
    timetable.import_zip(archive(tmp_path / "old.zip"))
    assert board(timetable, now="2026-10-10T13:59:00", horizon=60)[0]["line"] == "501"
    assert board(timetable, now="2026-10-11T13:59:00", horizon=60)[0]["line"] == "502"


def test_scheduled_updates_are_kept_until_previous_departures_expire(timetable, tmp_path):
    timetable.import_zip(archive(tmp_path / "next.zip", line="502", feed_start="20261011"))
    timetable.import_zip(archive(tmp_path / "later.zip", line="503", feed_start="20261013"))
    assert board(timetable, now="2026-10-10T13:59:00", horizon=60)[0]["line"] == "501"
    assert board(timetable, now="2026-10-11T13:59:00", horizon=60)[0]["line"] == "502"
    assert board(timetable, now="2026-10-13T13:59:00", horizon=60)[0]["line"] == "503"

    timetable.prune_history(at("2026-10-12T02:59:00"))
    assert len(list(timetable.directory.glob("schedule-history-*.sqlite3"))) == 2
    with timetable.snapshots() as snapshots:
        first = timetable.snapshot_for_day(snapshots, at("2026-10-10").date())
        timetable.prune_history(at("2026-10-12T04:00:00"))
        assert not first.path.exists()
        assert first.db.execute("SELECT line FROM routes").fetchone()[0] == "501"
    assert len(list(timetable.directory.glob("schedule-history-*.sqlite3"))) == 1
    timetable.prune_history(at("2026-10-15T12:00:00"))
    assert not list(timetable.directory.glob("schedule-history-*.sqlite3"))
    assert board(timetable, now="2026-10-15T13:59:00", horizon=60)[0]["line"] == "503"


@pytest.mark.parametrize("source_id,timezone,codes,grouped", [
    ("bratislava", "Europe/Bratislava", ("A", "B"), True),
    ("olomouc", "Europe/Prague", ("", ""), True),
    ("presov", "Europe/Bratislava", ("1", "2"), False),
    ("idsjmk", "Europe/Prague", ("", ""), False),
])
def test_source_stop_code_groups_and_direct_platforms(tmp_path, source_id, timezone, codes, grouped):
    configured = {key: replace(value, enabled=key == source_id) for key, value in source_settings().items()}
    settings = Settings(data_dir=tmp_path / "data", download_enabled=False, sources=configured)
    runtime = create_app(settings).state.sources[source_id]
    original = Timetable(runtime.timetable.directory, runtime.timetable.tz)
    feed = archive(tmp_path / "feed.zip", timezone=timezone, stop_headsign="Centrum",
                   shared_stop_code_platforms=codes)
    assert original.import_zip(feed)
    original_identity = original.download_identity()

    app = create_app(settings)
    timetable = app.state.sources[source_id].timetable
    assert timetable.ready
    assert {s["id"] for s in timetable.search("nadrazi")} == {"A", "B"}
    assert timetable.download_identity() == (None if grouped else original_identity)
    assert timetable.import_zip(feed) == grouped
    assert timetable.download_identity() == original_identity
    assert not timetable.import_zip(feed)

    prefix = f"/api/v1/sources/{source_id}/stops"
    with TestClient(app) as client:
        hits = client.get(prefix, params={"query": "nadrazi"}).json()["stops"]
        platform, = client.get(f"{prefix}/P").json()["platforms"]
        assert platform == {"id": "D", "name": "Původní uzel", "platform": "X",
                            "stop_key": timetable.detail("D")["stop_key"]}
        assert client.get(f"{prefix}/C").json()["platforms"] == []
        assert client.get(f"{prefix}/A").json()["id"] == "A"
        if not grouped:
            assert {hit["id"] for hit in hits} == {"A", "B"}
            return
        group, = hits
        assert group["platforms"] == 2
        detail = client.get(f"{prefix}/{group['id']}").json()
        assert [p["id"] for p in detail["platforms"]] == ["A", "B"]
        assert [p["platform"] for p in detail["platforms"]] == list(codes)
        if source_id == "olomouc":
            assert [p["label"] for p in detail["platforms"]] == ["501 → Centrum", "501 → Konečná"]
        assert [row["stop_id"] for row in board(timetable, group["id"])] == ["A", "B"]
        assert [row["stop_id"] for row in board(timetable, "A")] == ["A"]
        assert [row["stop_id"] for row in board(timetable, group["id"], direction="Konečná")] == ["B"]


def test_schedule_no_fake_zero_delay(timetable):
    row = board(timetable)[0]
    assert row["minutes_until"] == 1
    assert row["source"] == "schedule"
    assert row["delay_seconds"] is None and row["cancelled"] is None


def test_calendar_exclusion_and_previous_service_day(timetable):
    assert board(timetable, now="2026-10-12T13:59:00", horizon=60) == []
    row = board(timetable, now="2026-10-12T00:59:00", horizon=20)[0]
    assert row["service_date"] == "2026-10-11"
    assert row["departure_time"] == "2026-10-12T01:05:00+02:00"


def test_added_service_exception(timetable):
    import sqlite3

    with sqlite3.connect(timetable.path) as db:
        db.execute("UPDATE calendar SET days='0000000'")
        db.execute("INSERT INTO exceptions VALUES ('daily','20261011',1)")
    assert board(timetable)[0]["trip_id"] == "T"


def test_final_stop_not_a_departure(timetable):
    assert board(timetable, stop="C") == []


def test_filters(timetable):
    assert board(timetable, line="999") == []
    assert board(timetable, direction="Neexistuje") == []
    assert len(board(timetable, line="501", direction="Konečná", limit=1)) == 1


def test_time_and_normalization():
    assert seconds("25:05:00") == 90300
    assert normalize_stop("U01146Z03") == "U1146Z3"
    with pytest.raises(ValueError):
        seconds("12:99:00")


@pytest.mark.parametrize("value", ["2026-03-29", "2026-10-25"])
def test_gtfs_dst_noon_anchor(value):
    day = datetime.fromisoformat(value).date()
    assert datetime.fromtimestamp(service_epoch(day) + 12 * 3600, TZ).hour == 12


def vehicle_rt(now, age=0, stop="A", status=pb.VehiclePosition.STOPPED_AT):
    stamp = now.timestamp() - age
    return Snapshot(
        int(stamp),
        stamp,
        {
            ("T", ""): {
                "id": "V",
                "label": "Bus",
                "trip_id": "T",
                "start_date": "",
                "timestamp": stamp,
                "stop_id": stop,
                "sequence": 1,
                "status": status,
                "position": {"lat": 49, "lon": 16},
                "bearing": None,
            }
        },
        {},
        [],
    )


def test_vehicle_estimate_and_staleness(timetable):
    now = at("2026-10-11T14:03:00")
    rt = Realtime()
    rt.snapshot = vehicle_rt(now)
    row = board(timetable, stop="B", now=now.isoformat(), rt=rt)[0]
    assert row["source"] == "vehicle_estimate" and row["delay_seconds"] == 180
    assert row["departure_time_display"] == "14:13"
    rt.snapshot = vehicle_rt(now, age=181)
    row = board(timetable, stop="B", now=now.isoformat(), rt=rt)[0]
    assert row["source"] == "schedule" and row["delay_seconds"] is None


def test_no_vehicle_early_departure(timetable):
    now = at("2026-10-11T13:59:00")
    rt = Realtime()
    rt.snapshot = vehicle_rt(now)
    assert board(timetable, rt=rt)[0]["delay_seconds"] == 0


def test_trip_update_cancel_and_no_data(timetable):
    now = at("2026-10-11T14:03:00")
    rt = Realtime()
    u = pb.TripUpdate()
    u.trip.trip_id = "T"
    u.timestamp = int(now.timestamp())
    s = u.stop_time_update.add()
    s.stop_sequence = 2
    s.departure.delay = 240
    rt.snapshot = Snapshot(int(now.timestamp()), now.timestamp(), {}, {("T", ""): u}, [])
    row = board(timetable, stop="B", now=now.isoformat(), rt=rt)[0]
    assert row["delay_seconds"] == 240 and row["source"] == "trip_update"
    s.schedule_relationship = pb.TripUpdate.StopTimeUpdate.NO_DATA
    assert board(timetable, stop="B", now=now.isoformat(), rt=rt)[0]["source"] == "schedule"
    u.trip.schedule_relationship = pb.TripDescriptor.CANCELED
    assert board(timetable, stop="B", now=now.isoformat(), rt=rt)[0]["cancelled"] is True


def test_repeated_stop_without_sequence_is_not_guessed(timetable):
    now = at("2026-10-11T14:03:00")
    rt = Realtime()
    rt.snapshot = vehicle_rt(now)
    rt.snapshot.vehicles[("T", "")]["sequence"] = None
    with timetable.connect() as db:
        stops = timetable.trip_stops(db, "T")
        row = dict(db.execute("SELECT * FROM times WHERE trip_id='T' AND seq=2").fetchone())
    assert (
        rt.estimate(
            row, now.date(), service_epoch(now.date()), [stops[0], stops[0], *stops[1:]], now.timestamp()
        )
        == {}
    )


def test_feed_parsing(monkeypatch):
    now = at("2026-10-11T14:03:00").timestamp()
    monkeypatch.setattr("api.realtime.time.time", lambda: now)
    f = pb.FeedMessage()
    f.header.gtfs_realtime_version = "2.0"
    f.header.timestamp = int(now)
    v = f.entity.add()
    v.id = "1"
    v.vehicle.trip.trip_id = "T"
    v.vehicle.stop_id = "U01146Z03"
    v.vehicle.position.latitude = 49
    v.vehicle.position.longitude = 16
    rt = Realtime()
    rt.ingest(f.SerializeToString())
    assert rt.snapshot.vehicles[("T", "")]["stop_id"] == "U1146Z3"
    f.header.incrementality = pb.FeedHeader.DIFFERENTIAL
    with pytest.raises(ValueError):
        rt.ingest(f.SerializeToString())
    assert len(rt.snapshot.vehicles) == 1


def test_api_readiness_missing_ids_and_bounds(tmp_path):
    app = create_app(Settings(
                         data_dir=tmp_path / "app",
                         download_enabled=False,
                         sources={
                             **source_settings(),
                             "idsjmk": replace(
                                 source_settings()["idsjmk"],
                                 realtime_enabled=True,
                             ),
                         },
                     ))
    with TestClient(app) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 503
        assert client.get(f"{JMK_API}/stops").status_code == 503
        app.state.timetable.import_zip(archive(tmp_path / "feed.zip"))
        assert client.get("/health/ready").status_code == 200
        assert client.get(f"{JMK_API}/stops/nope").status_code == 404
        assert client.get(f"{JMK_API}/stops/P/departures?limit=99999").status_code == 422
        assert client.get(f"{JMK_API}/trips/T?service_date=2026-99-99").status_code == 422
        assert client.get(f"{JMK_API}/stops?query=nadrazi").json()["stops"][0]["id"] == "P"
        assert client.get(f"{JMK_API}/trips/T?service_date=2026-10-11").json()["active"] is True
        assert client.get(f"{JMK_API}/trips/T?service_date=2026-10-12").json()["active"] is False
        assert client.get(f"{JMK_API}/status").json()["instance_id"]


def test_implausible_vehicle_position_is_not_mapped(monkeypatch):
    now = at("2026-10-11T14:03:00")
    monkeypatch.setattr("api.realtime.time.time", lambda: now.timestamp())
    rt = Realtime()
    rt.snapshot = vehicle_rt(now)
    rt.snapshot.vehicles[("T", "")]["position"]["lon"] = 12
    vehicle = rt.vehicle_list("T", [{"lat": 49, "lon": 16}], now.date())[0]
    assert vehicle["position"] is None
    assert vehicle["position_valid"] is False


def test_explicit_future_cancellation(timetable):
    now = at("2026-10-11T14:03:00")
    u = pb.TripUpdate()
    u.trip.trip_id = "T"
    u.trip.start_date = "20261013"
    u.trip.schedule_relationship = pb.TripDescriptor.CANCELED
    rt = Realtime()
    rt.snapshot = Snapshot(int(now.timestamp()), now.timestamp(), {}, {("T", "20261013"): u}, [])
    with timetable.connect() as db:
        stops = timetable.trip_stops(db, "T")
        row = dict(db.execute("SELECT * FROM times WHERE trip_id='T' AND seq=2").fetchone())
    day = at("2026-10-13T14:00:00").date()
    assert rt.estimate(row, day, service_epoch(day), stops, now.timestamp())["cancelled"] is True


def test_previous_departure_is_separate_and_filters_apply(timetable):
    now = at("2026-10-11T18:00:00")
    result = timetable.departures("P", Realtime(), now, limit=1, previous_limit=1)
    assert len(result["departures"]) == 1
    previous = result["previous_departures"]
    assert len(previous) == 1
    assert previous[0]["trip_id"] == "T"
    assert previous[0]["minutes_until"] == -240
    assert previous[0]["source"] == "schedule"
    assert timetable.departures("P", Realtime(), now)["previous_departures"] == []
    for kwargs in ({"line": "999"}, {"direction": "Neexistuje"}):
        assert (
            timetable.departures("P", Realtime(), now, previous_limit=1, **kwargs)["previous_departures"]
            == []
        )
    assert timetable.departures("C", Realtime(), now, previous_limit=1)["previous_departures"] == []


def test_previous_midnight_service_calendar_and_empty_future(timetable):
    result = timetable.departures("A", Realtime(), at("2026-10-12T01:06:00"), horizon=60, previous_limit=2)
    assert result["departures"] == []
    assert [r["trip_id"] for r in result["previous_departures"]] == ["N", "T"]
    assert result["previous_departures"][0]["service_date"] == "2026-10-11"
    # October 12 is excluded; neither its afternoon trip nor its 25:05 service runs.
    assert (
        timetable.departures("A", Realtime(), at("2026-10-13T01:06:00"), previous_limit=1)[
            "previous_departures"
        ]
        == []
    )


def test_delayed_future_departure_not_in_previous(timetable):
    now = at("2026-10-11T14:03:00")
    update = pb.TripUpdate()
    update.trip.trip_id = "T"
    update.timestamp = int(now.timestamp())
    stop = update.stop_time_update.add()
    stop.stop_sequence = 1
    stop.departure.delay = 300
    rt = Realtime()
    rt.snapshot = Snapshot(int(now.timestamp()), now.timestamp(), {}, {("T", ""): update}, [])
    result = timetable.departures("A", rt, now, previous_limit=1)
    assert result["departures"][0]["trip_id"] == "T"
    assert result["departures"][0]["minutes_until"] == 2
    assert result["previous_departures"][0]["trip_id"] == "N"


def test_map_badge_after_vehicle_passed_stop_without_delay_estimate(timetable):
    now = at("2026-10-11T14:11:00")
    rt = Realtime()
    rt.snapshot = vehicle_rt(now, stop="B")
    rt.snapshot.vehicles[("T", "")].update(sequence=2, position={"lat": 49.01, "lon": 16.01})
    result = timetable.departures("A", rt, now, previous_limit=1)
    row = result["previous_departures"][0]
    assert row["source"] == "schedule" and row["vehicle_id"] is None
    assert row["has_vehicle_position"] is True
    assert rt.trip_vehicles("T", timetable.trip("T", now.date())["stops"], now.date(), now.timestamp())[0][
        "position"
    ]
    # Reused trip IDs must not advertise today's vehicle on tomorrow's service.
    assert not any(r["has_vehicle_position"] for r in result["departures"])


@pytest.mark.parametrize("unusable", ["stale", "wrong_day", "bad_gps", "no_position", "old_feed"])
def test_map_badge_rejects_unusable_position(timetable, unusable):
    now = at("2026-10-11T13:59:00")
    rt = Realtime()
    rt.snapshot = vehicle_rt(now)
    vehicle = rt.snapshot.vehicles[("T", "")]
    if unusable == "stale":
        vehicle["timestamp"] -= 181
    elif unusable == "wrong_day":
        vehicle["start_date"] = "20261010"
    elif unusable == "bad_gps":
        vehicle["position"]["lon"] = 12
    elif unusable == "no_position":
        vehicle["position"] = None
    else:
        rt.snapshot = Snapshot(int(now.timestamp()) - 181, now.timestamp(), rt.snapshot.vehicles)
    assert board(timetable, rt=rt)[0]["has_vehicle_position"] is False


def test_previous_api_schema_and_bounds(tmp_path):
    app = create_app(Settings(
                         data_dir=tmp_path / "app",
                         download_enabled=False,
                         sources={
                             **source_settings(),
                             "idsjmk": replace(
                                 source_settings()["idsjmk"],
                                 realtime_enabled=True,
                             ),
                         },
                     ))
    with TestClient(app) as client:
        app.state.timetable.import_zip(archive(tmp_path / "feed.zip"))
        for value in (-1, 11):
            assert client.get(f"{JMK_API}/stops/P/departures?previous_limit={value}").status_code == 422
        response = client.get(f"{JMK_API}/stops/P/departures?previous_limit=1")
        assert response.status_code == 200
        data = response.json()
        assert "previous_departures" in data
        for row in data["departures"] + data["previous_departures"]:
            assert isinstance(row["has_vehicle_position"], bool)


@pytest.mark.parametrize("raw, expected", [(0, None), (1, True), (2, False)])
def test_planned_vehicle_features(timetable, raw, expected):
    import sqlite3

    with sqlite3.connect(timetable.path) as db:
        db.execute("UPDATE trips SET wheelchair=?,bikes=? WHERE id='T'", (raw, raw))
    row = board(timetable)[0]
    assert row["wheelchair_accessible"] is expected
    assert row["bikes_allowed"] is expected
    trip = timetable.trip("T", at("2026-10-11").date())
    assert trip["wheelchair_accessible"] is expected
    assert trip["bikes_allowed"] is expected


@pytest.mark.parametrize("schema_version", [None, 1, 999])
def test_unsupported_database_is_rejected_without_writing(timetable, schema_version):
    import json
    import sqlite3

    with sqlite3.connect(timetable.path) as db:
        db.execute("DELETE FROM meta WHERE key='schema_version'")
        if schema_version is not None:
            db.execute("INSERT INTO meta VALUES ('schema_version', ?)", (json.dumps(schema_version),))
    original = timetable.path.read_bytes()
    with pytest.raises(ValueError, match="Nepodporovaný formát"):
        Timetable(timetable.directory)
    assert timetable.path.read_bytes() == original


def test_current_database_opens_without_migration(timetable):
    original = timetable.path.read_bytes()
    restored = Timetable(timetable.directory)
    assert board(restored)[0]["bikes_allowed"] is True
    assert timetable.path.read_bytes() == original


def test_import_reads_planned_vehicle_features(timetable):
    rows = board(timetable)
    assert rows[0]["wheelchair_accessible"] is True
    assert rows[0]["bikes_allowed"] is True
    assert rows[1]["wheelchair_accessible"] is False
    assert rows[1]["bikes_allowed"] is None


def test_source_outage_keeps_imported_schedule(tmp_path, monkeypatch):
    import time

    import httpx

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(503, request=request))
    monkeypatch.setattr(
        "api.main.httpx.AsyncClient", lambda **kwargs: real_client(transport=transport, **kwargs)
    )
    app = create_app(Settings(
                         data_dir=tmp_path / "app",
                         download_enabled=True,
                         sources={
                             **source_settings(),
                             "idsjmk": replace(
                                 source_settings()["idsjmk"],
                                 realtime_enabled=True,
                             ),
                         },
                     ))
    app.state.timetable.import_zip(archive(tmp_path / "feed.zip"))
    with TestClient(app) as client:
        client.get(f"{JMK_API}/vehicles")  # Realtime starts only on demand.
        for _ in range(100):
            status = client.get(f"{JMK_API}/status").json()
            if status["gtfs_error"] and status["realtime_error"]:
                break
            time.sleep(0.01)
        assert status["gtfs_error"] == "HTTPStatusError"
        assert status["realtime_error"] == "HTTPStatusError"
        assert status["ready"] and status["realtime"]["stale"]
        assert client.get("/health/ready").status_code == 200
        assert client.get(f"{JMK_API}/stops?query=nadrazi").json()["stops"][0]["id"] == "P"


@pytest.mark.parametrize("status,label", [
    (pb.VehiclePosition.IN_TRANSIT_TO, "in_transit_to"),
    (pb.VehiclePosition.INCOMING_AT, "incoming_at"),
    (pb.VehiclePosition.STOPPED_AT, "stopped_at"),
])
def test_vehicle_reports_unique_stop_without_sequence(timetable, status, label):
    now = at("2026-10-11T14:03:00")
    rt = Realtime()
    rt.snapshot = vehicle_rt(now, stop="B", status=status)
    rt.snapshot.vehicles[("T", "")]["sequence"] = None
    stops = timetable.trip("T", now.date())["stops"]
    vehicle = rt.trip_vehicles("T", stops, now.date(), now.timestamp())[0]
    current = vehicle["current_stop"]
    assert (current["stop_id"], current["stop_sequence"], current["status"], current["source"]) == (
        "B", 2, label, "realtime"
    )


@pytest.mark.parametrize("case", ["repeated", "conflicting", "missing", "stale", "no_position"])
def test_vehicle_stop_is_not_guessed(timetable, case):
    now = at("2026-10-11T14:03:00")
    rt = Realtime()
    rt.snapshot = vehicle_rt(now)
    v = rt.snapshot.vehicles[("T", "")]
    stops = timetable.trip("T", now.date())["stops"]
    if case == "repeated":
        v["sequence"] = None
        stops.append({**stops[0], "seq": 4})
    elif case == "conflicting":
        v["sequence"] = 2  # Stop ID still reports A, sequence 2 belongs to B.
    elif case == "missing":
        v.update(sequence=None, stop_id="")
    elif case == "stale":
        v["timestamp"] -= 181
    else:
        v["position"] = None
    assert rt.vehicle_list("T", stops, now.date(), now=now.timestamp())[0]["current_stop"] is None


def test_vehicle_stop_sequence_disambiguates_loop_and_updates(timetable):
    now = at("2026-10-11T14:03:00")
    rt = Realtime()
    rt.snapshot = vehicle_rt(now, status=pb.VehiclePosition.IN_TRANSIT_TO)
    v = rt.snapshot.vehicles[("T", "")]
    stops = timetable.trip("T", now.date())["stops"]
    stops.append({**stops[0], "seq": 4})
    v["sequence"] = 4
    current = rt.vehicle_list("T", stops, now.date(), now=now.timestamp())[0]["current_stop"]
    assert current["stop_sequence"] == 4
    v.update(sequence=2, stop_id="B")
    assert rt.vehicle_list("T", stops, now.date(), now=now.timestamp())[0]["current_stop"]["stop_id"] == "B"


@pytest.mark.parametrize("case,expected", [
    ("at_origin", "before_departure"),
    ("away_from_origin", "in_transit_to"),
    ("after_start", "in_transit_to"),
    ("later_stop", "in_transit_to"),
])
def test_vehicle_before_planned_start(timetable, case, expected):
    now = at("2026-10-11T13:55:00" if case != "after_start" else "2026-10-11T14:01:00")
    rt = Realtime()
    rt.snapshot = vehicle_rt(now, stop="B", status=pb.VehiclePosition.IN_TRANSIT_TO)
    v = rt.snapshot.vehicles[("T", "")]
    v["sequence"] = None
    if case == "away_from_origin":
        v["position"] = {"lat": 49.005, "lon": 16.005}
    elif case == "later_stop":
        v["stop_id"] = "C"
    stops = timetable.trip("T", now.date())["stops"]
    current = rt.trip_vehicles("T", stops, now.date(), now.timestamp())[0]["current_stop"]
    assert current["status"] == expected
    if expected == "before_departure":
        assert current["stop_id"] == "A"
        assert current["source"] == "schedule_and_position"


def test_trip_current_stop_includes_its_own_delay(timetable):
    now = at("2026-10-11T14:13:00")
    rt = Realtime()
    rt.snapshot = vehicle_rt(now, stop="B")
    rt.snapshot.vehicles[("T", "")].update(sequence=2, position={"lat": 49.01, "lon": 16.01})
    stops = timetable.trip("T", now.date())["stops"]
    current = rt.trip_vehicles("T", stops, now.date(), now.timestamp())[0]["current_stop"]
    assert current["delay_seconds"] == 180
    assert current["delay_source"] == "vehicle_estimate"


@pytest.mark.parametrize("raw, mode", [(0, "tram"), (2, "rail"), (3, "bus"), (11, "trolleybus"),
                                      (100, "rail"), (109, "rail"), (700, "bus"), (714, "bus"),
                                      (800, "trolleybus"), (900, "tram"), (9999, "unknown")])
def test_transport_type_in_board_previous_and_trip(timetable, raw, mode):
    import sqlite3

    with sqlite3.connect(timetable.path) as db:
        db.execute("UPDATE routes SET type=?", (raw,))
    result = timetable.departures("A", Realtime(), at("2026-10-11T14:01:00"), previous_limit=1)
    assert result["departures"] and result["previous_departures"]
    for row in result["departures"] + result["previous_departures"]:
        assert (row["route_type"], row["transport_mode"]) == (raw, mode)
    trip = timetable.trip("T", at("2026-10-11").date())
    assert (trip["route_type"], trip["transport_mode"]) == (raw, mode)


def test_transport_fields_survive_api_serialization(tmp_path, monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return at("2026-10-11T13:55:00").astimezone(tz)

    monkeypatch.setattr("api.main.datetime", FixedDatetime)
    app = create_app(Settings(
                         data_dir=tmp_path / "app",
                         download_enabled=False,
                         sources={
                             **source_settings(),
                             "idsjmk": replace(
                                 source_settings()["idsjmk"],
                                 realtime_enabled=True,
                             ),
                         },
                     ))
    with TestClient(app) as client:
        app.state.timetable.import_zip(archive(tmp_path / "feed.zip"))
        board_response = client.get(f"{JMK_API}/stops/P/departures?previous_limit=1").json()
        rows = board_response["departures"] + board_response["previous_departures"]
        assert rows
        for row in rows:
            assert row["route_type"] == 3
            assert row["transport_mode"] == "bus"
        trip = client.get(f"{JMK_API}/trips/T?service_date=2026-10-11").json()
        assert trip["route_type"] == 3 and trip["transport_mode"] == "bus"
        schema = client.get("/openapi.json").json()["components"]["schemas"]["Departure"]
        assert "route_type" in schema["required"]
        assert "transport_mode" in schema["required"]


def test_map_catalogue_and_direction_filters(timetable):
    from api.models import MapSelection
    from api.vehicle_map import catalogue, map_vehicles

    now = at('2026-10-11T14:03:00')
    rt = Realtime()
    rt.snapshot = vehicle_rt(now)
    route = catalogue(timetable)['routes'][0]
    assert route['id'] == 'R'
    assert route['directions'] == [{'id': '0', 'label': 'Konečná'}]
    for direction in ('*', '0'):
        rows = map_vehicles(timetable, rt, [MapSelection(route_id='R', direction=direction)], True, now)
        assert len(rows['vehicles']) == 1
        assert rows['vehicles'][0]['destination'] == 'Konečná'
    assert not map_vehicles(timetable, rt, [MapSelection(route_id='R', direction='1')], True, now)['vehicles']
    assert not map_vehicles(timetable, rt, [], True, now)['vehicles']
    selection = [MapSelection(route_id='R')]
    assert not map_vehicles(timetable, rt, selection, False, now)['vehicles']
    rt.snapshot = vehicle_rt(now, age=181)
    assert not map_vehicles(timetable, rt, selection, True, now)['vehicles']
    rt.snapshot = vehicle_rt(now)
    rt.snapshot.vehicles[('T', '')]['position'] = {'lat': 0, 'lon': 0}
    assert not map_vehicles(timetable, rt, selection, True, now)['vehicles']


def test_map_previous_service_day_and_calendar(timetable, tmp_path):
    from api.models import MapSelection
    from api.vehicle_map import map_vehicles

    timetable.import_zip(archive(tmp_path / "next.zip", line="502", feed_start="20261012"))
    now = at('2026-10-12T01:10:00')
    rt = Realtime()
    vehicle = vehicle_rt(now).vehicles[('T', '')]
    vehicle.update(trip_id='N')
    rt.snapshot = Snapshot(int(now.timestamp()), now.timestamp(), {('N', ''): vehicle})
    rows = map_vehicles(timetable, rt, [MapSelection(route_id='R')], True, now)['vehicles']
    assert len(rows) == 1
    assert rows[0]['service_date'] == '2026-10-11'
    assert rows[0]['line'] == '501'
    now = at('2026-10-12T14:03:00')
    rt.snapshot = vehicle_rt(now)
    assert not map_vehicles(timetable, rt, [MapSelection(route_id='R')], True, now)['vehicles']


def test_map_api_contract(tmp_path):
    app = create_app(Settings(
                         data_dir=tmp_path / "app",
                         download_enabled=False,
                         sources={
                             **source_settings(),
                             "idsjmk": replace(
                                 source_settings()["idsjmk"],
                                 realtime_enabled=False,
                             ),
                         },
                     ))
    with TestClient(app) as client:
        assert client.get(f"{JMK_API}/map/routes").status_code == 503
        app.state.timetable.import_zip(archive(tmp_path / "feed.zip"))
        assert client.get(f"{JMK_API}/map/routes").json()["routes"][0]["id"] == "R"
        selection = {"route_id": "R", "direction": "*"}
        data = client.post(f"{JMK_API}/map/vehicles", json=[selection]).json()
        assert data["realtime_enabled"] is False
        assert data["vehicles"] == []
        stops = client.post(f"{JMK_API}/map/stops", json=[selection]).json()["stops"]
        assert {s["stop_id"] for s in stops} == {"A", "B", "C"}
        assert client.post(f"{JMK_API}/map/stops", json=[]).json() == {"stops": []}
        assert client.post(f"{JMK_API}/map/stops", json=[selection] * 21).status_code == 422
        assert client.post(f"{JMK_API}/map/vehicles", json=[selection] * 21).status_code == 422
        assert client.post(f"{JMK_API}/map/vehicles", json=[{"route_id": ""}]).status_code == 422


def test_map_stops_include_all_variants_without_live_vehicles(timetable):
    import sqlite3

    from api.models import MapSelection
    from api.vehicle_map import map_stops

    # A different direction shares some stops but has its own platform.
    with sqlite3.connect(timetable.path) as db:
        db.execute("UPDATE trips SET direction='1' WHERE id='N'")
        db.execute("UPDATE times SET stop_id='P' WHERE trip_id='N' AND seq=1")
        db.commit()
    forward = map_stops(timetable, [MapSelection(route_id='R', direction='0')])['stops']
    assert {s['stop_id'] for s in forward} == {'A', 'B', 'C'}
    assert all(s['direction'] == '0' for s in forward)
    backward = map_stops(timetable, [MapSelection(route_id='R', direction='1')])['stops']
    assert {s['stop_id'] for s in backward} == {'P', 'C'}
    both = map_stops(timetable, [MapSelection(route_id='R')])['stops']
    assert len(both) == 5
    assert all(s['route_id'] == 'R' and s['line'] == '501' for s in both)
    assert map_stops(timetable, []) == {'stops': []}
    assert map_stops(timetable, [MapSelection(route_id="R' OR 1=1 --")]) == {'stops': []}


@pytest.mark.parametrize('server_realtime', [False, True])
def test_schedule_only_requests_never_wake_downloader(tmp_path, monkeypatch, server_realtime):
    from unittest.mock import AsyncMock

    update = AsyncMock(return_value=True)
    monkeypatch.setattr('api.main.SourceDownloader.update', update)
    app = create_app(Settings(
                         data_dir=tmp_path / 'app',
                         sources={
                             **source_settings(),
                             "idsjmk": replace(
                                 source_settings()["idsjmk"],
                                 realtime_enabled=server_realtime,
                             ),
                         },
                     ))
    app.state.timetable.import_zip(archive(tmp_path / 'feed.zip'))
    with TestClient(app) as client:
        for path in (
            '/health/live', '/health/ready', f'{JMK_API}/status', f'{JMK_API}/statistics',
            f'{JMK_API}/statistics/cumulative', f'{JMK_API}/stops', f'{JMK_API}/stops/P',
            f'{JMK_API}/map/routes', f'{JMK_API}/stops/P/departures?realtime=false',
            f'{JMK_API}/trips/T?service_date=2026-10-11&realtime=false',
            f'{JMK_API}/vehicles?realtime=false',
        ):
            assert client.get(path).status_code == 200
        assert client.post(f'{JMK_API}/map/stops', json=[{'route_id': 'R'}]).status_code == 200
        response = client.post(
            f'{JMK_API}/map/vehicles', params={'realtime': 'false'}, json=[{'route_id': 'R'}]
        )
        assert response.status_code == 200
        assert client.post(f'{JMK_API}/map/vehicles', json=[]).status_code == 200
        assert client.get(f'{JMK_API}/stops/missing/departures').status_code == 404
        assert client.get(f'{JMK_API}/stops/P/departures?realtime=invalid').status_code == 422
        assert client.get(f'{JMK_API}/trips/T?service_date=2026-10-12').status_code == 200  # No service.
        if not server_realtime:
            board = client.get(f'{JMK_API}/stops/P/departures?realtime=true').json()
            assert board['realtime_enabled'] is False
        assert app.state.realtime_demand.last_demand is None
        assert [call.args[1] for call in update.await_args_list] == ['gtfs']


@pytest.mark.parametrize('path,payload', [
    (f'{JMK_API}/stops/P/departures?realtime=true', None),
    (f'{JMK_API}/stops/P/departures', None),  # Existing clients keep requesting realtime.
    (f'{JMK_API}/trips/T?service_date=2026-10-11&realtime=true', None),
    (f'{JMK_API}/vehicles?realtime=true', None),
    (f'{JMK_API}/map/vehicles?realtime=true', [{'route_id': 'R'}]),
])
def test_realtime_endpoints_wake_one_shared_download(tmp_path, monkeypatch, path, payload):
    from unittest.mock import AsyncMock

    monkeypatch.setattr('api.main.time.time', lambda: at('2026-10-11T14:00:00').timestamp())

    update = AsyncMock(return_value=True)
    monkeypatch.setattr('api.main.SourceDownloader.update', update)
    app = create_app(Settings(
                         data_dir=tmp_path / 'app',
                         sources={
                             **source_settings(),
                             "idsjmk": replace(
                                 source_settings()["idsjmk"],
                                 realtime_enabled=True,
                             ),
                         },
                     ))
    app.state.timetable.import_zip(archive(tmp_path / 'feed.zip'))
    with TestClient(app) as client:
        assert client.get(f'{JMK_API}/status').json()['realtime']['download_state'] == 'idle'
        response = client.get(path) if payload is None else client.post(path, json=payload)
        assert response.status_code == 200
        assert client.get(f'{JMK_API}/status').json()['realtime']['download_state'] == 'active'
        stamp = app.state.realtime_demand.last_demand
        client.get(f'{JMK_API}/stops/P/departures?realtime=false')
        assert app.state.realtime_demand.last_demand == stamp
        client.get(f'{JMK_API}/vehicles')
        assert [call.args[1] for call in update.await_args_list].count('realtime') == 1


def test_opt_out_ignores_warm_cache_and_recomputes_departures(tmp_path, monkeypatch):
    now = at('2026-10-11T14:01:00')

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr('api.main.datetime', FixedDatetime)
    monkeypatch.setattr('api.realtime.time.time', lambda: now.timestamp())
    app = create_app(Settings(
                         data_dir=tmp_path / 'app',
                         download_enabled=False,
                         sources={
                             **source_settings(),
                             "idsjmk": replace(
                                 source_settings()["idsjmk"],
                                 realtime_enabled=True,
                             ),
                         },
                     ))
    app.state.timetable.import_zip(archive(tmp_path / 'feed.zip'))
    feed = pb.FeedMessage()
    feed.header.gtfs_realtime_version = '2.0'
    feed.header.timestamp = int(now.timestamp())
    entity = feed.entity.add()
    entity.id = 'delay'
    entity.trip_update.trip.trip_id = 'T'
    entity.trip_update.trip.start_date = '20261011'
    stop = entity.trip_update.stop_time_update.add()
    stop.stop_sequence = 1
    stop.departure.delay = 300
    app.state.realtime.ingest(feed.SerializeToString())
    with TestClient(app) as client:
        rt = client.get(f'{JMK_API}/stops/P/departures?previous_limit=1').json()
        assert rt['departures'][0]['trip_id'] == 'T'
        assert rt['departures'][0]['delay_seconds'] == 300
        plain = client.get(f'{JMK_API}/stops/P/departures?realtime=false&previous_limit=1').json()
        assert plain['realtime_enabled'] is False
        assert plain['departures'][0]['trip_id'] == 'N'
        assert plain['previous_departures'][0]['trip_id'] == 'T'
        assert plain['previous_departures'][0]['minutes_until'] == -1
        assert not {'alerts', 'alerts_stale', 'alerts_updated_at', 'realtime_stale'} & plain.keys()
        for row in plain['departures'] + plain['previous_departures']:
            assert row['source'] == 'schedule'
            assert row['departure_time'] == row['scheduled_departure']
            assert not {'delay_seconds', 'cancelled', 'estimated_departure', 'vehicle_id',
                        'has_vehicle_position', 'realtime_updated_at'} & row.keys()
        assert 'vehicles' not in client.get(
            f'{JMK_API}/trips/T?service_date=2026-10-11&realtime=false'
        ).json()
        vehicles = client.get(f'{JMK_API}/vehicles?realtime=false').json()
        assert vehicles == {'realtime_enabled': False, 'vehicles': []}
        mapped = client.post(f'{JMK_API}/map/vehicles?realtime=false', json=[{'route_id': 'R'}]).json()
        assert mapped['vehicles'] == [] and mapped['updated_at'] is None
        # Opting out must not purge data used by another client.
        assert client.get(f'{JMK_API}/stops/P/departures').json()['departures'][0]['delay_seconds'] == 300


def test_irrelevant_trip_and_map_queries_do_not_extend_downloads(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    update = AsyncMock(return_value=True)
    monkeypatch.setattr('api.main.SourceDownloader.update', update)
    monkeypatch.setattr('api.main.time.time', lambda: at('2026-10-13T14:00:00').timestamp())
    app = create_app(Settings(
                         data_dir=tmp_path / 'app',
                         sources={
                             **source_settings(),
                             "idsjmk": replace(
                                 source_settings()["idsjmk"],
                                 realtime_enabled=True,
                             ),
                         },
                     ))
    app.state.timetable.import_zip(archive(tmp_path / 'feed.zip'))
    with TestClient(app) as client:
        for path in (f'{JMK_API}/vehicles?trip_id=missing',
                     f'{JMK_API}/trips/T?service_date=2026-10-11',
                     f'{JMK_API}/trips/T?service_date=2026-10-14'):
            assert client.get(path).status_code == 200
        for selection in ({'route_id': 'missing'}, {'route_id': 'R', 'direction': 'missing'}):
            assert client.post(f'{JMK_API}/map/vehicles', json=[selection]).json()['vehicles'] == []
        assert app.state.realtime_demand.last_demand is None
        assert [call.args[1] for call in update.await_args_list] == ['gtfs']


def test_board_uses_one_snapshot_if_feed_changes_during_response(tmp_path, monkeypatch):
    import time

    app = create_app(Settings(
                         data_dir=tmp_path / 'app',
                         download_enabled=False,
                         sources={
                             **source_settings(),
                             "idsjmk": replace(
                                 source_settings()["idsjmk"],
                                 realtime_enabled=True,
                             ),
                         },
                     ))
    app.state.timetable.import_zip(archive(tmp_path / 'feed.zip'))
    stamp = int(time.time())
    app.state.realtime.snapshot = Snapshot(stamp, stamp)
    original = app.state.timetable.departures

    def replace_snapshot(*args, **kwargs):
        result = original(*args, **kwargs)
        app.state.realtime.snapshot = Snapshot()
        return result

    monkeypatch.setattr(app.state.timetable, 'departures', replace_snapshot)
    with TestClient(app) as client:
        data = client.get(f'{JMK_API}/stops/P/departures').json()
        assert not data['realtime_stale'] and not data['alerts_stale']
        assert data['alerts_updated_at'] is not None
        assert app.state.realtime.snapshot.timestamp == 0


@pytest.mark.parametrize('bearing', [float('nan'), float('inf'), -10, 361])
def test_invalid_bearings_do_not_break_json_responses(bearing):
    import json
    import time

    feed = pb.FeedMessage()
    feed.header.gtfs_realtime_version = '2.0'
    feed.header.timestamp = int(time.time())
    entity = feed.entity.add()
    entity.id = 'vehicle'
    entity.vehicle.trip.trip_id = 'T'
    entity.vehicle.position.latitude = 49
    entity.vehicle.position.longitude = 16
    entity.vehicle.position.bearing = bearing
    realtime = Realtime()
    realtime.ingest(feed.SerializeToString())
    data = realtime.vehicle_list()
    assert data[0]['bearing'] is None
    json.dumps(data, allow_nan=False)


@pytest.mark.parametrize('coordinate', ['nan', 'inf', '999'])
def test_invalid_stop_coordinates_preserve_previous_schedule(timetable, tmp_path, coordinate):
    old = timetable.metadata()['sha256']
    path = archive(tmp_path / 'invalid.zip')
    with zipfile.ZipFile(path) as z:
        files = {name: z.read(name) for name in z.namelist()}
    files['stops.txt'] = files['stops.txt'].replace(b',49,16,', f',{coordinate},16,'.encode())
    with zipfile.ZipFile(path, 'w') as z:
        for name, content in files.items():
            z.writestr(name, content)
    with pytest.raises(ValueError, match='souřadnice'):
        timetable.import_zip(path)
    assert timetable.metadata()['sha256'] == old


def test_concurrent_http_clients_share_one_upstream_refresh(tmp_path, monkeypatch):
    import asyncio
    import time

    import httpx

    calls = []
    app = create_app(Settings(
                         data_dir=tmp_path / 'app',
                         sources={
                             **source_settings(),
                             "idsjmk": replace(
                                 source_settings()["idsjmk"],
                                 realtime_enabled=True,
                             ),
                         },
                     ))
    app.state.timetable.import_zip(archive(tmp_path / 'feed.zip'))

    async def update(self, client, source, *args, **kwargs):
        calls.append(source)
        if source == 'realtime':
            await asyncio.sleep(0.02)
            app.state.realtime.snapshot = Snapshot(int(time.time()), time.time())
        return True

    monkeypatch.setattr('api.main.SourceDownloader.update', update)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as c:
                results = await asyncio.gather(*(
                    c.get(f'{JMK_API}/vehicles' + ('?realtime=false' if i % 2 else '')) for i in range(40)
                ))
                assert all(r.status_code == 200 for r in results)
                assert calls.count('realtime') == 1
                assert calls.count('gtfs') == 1
    asyncio.run(run())


def test_restart_does_not_bypass_upstream_retry_after(tmp_path, monkeypatch):
    import time
    from unittest.mock import AsyncMock

    from api.downloads import source_key
    from api.statistics import Statistics

    settings = Settings(
                   data_dir=tmp_path / 'app',
                   sources={
                       **source_settings(),
                       "idsjmk": replace(
                           source_settings()["idsjmk"],
                           realtime_enabled=True,
                       ),
                   },
               )
    settings.data_dir.mkdir()
    stats = Statistics(settings.data_dir)
    jmk = settings.sources["idsjmk"]
    for name, url in (('gtfs', jmk.gtfs_url), ('realtime', jmk.realtime_url)):
        stats.record(name, state={
            'url_key': source_key(url), 'next_check_at': time.time() + 7200,
            'last_error': 'HTTPStatusError', 'consecutive_errors': 1,
        })
    app = create_app(settings)
    app.state.timetable.import_zip(archive(tmp_path / 'feed.zip'))
    update = AsyncMock()
    monkeypatch.setattr('api.main.SourceDownloader.update', update)
    with TestClient(app) as client:
        assert client.get(f'{JMK_API}/vehicles').status_code == 200
        assert client.get(f'{JMK_API}/stops/P/departures').status_code == 200
        status = client.get(f'{JMK_API}/status').json()
        assert isinstance(status['downloads']['realtime']['next_check_at'], str)
        assert status['downloads']['realtime']['consecutive_errors'] == 1
        assert status['gtfs_error'] == status['realtime_error'] == 'HTTPStatusError'
        update.assert_not_called()


@pytest.mark.parametrize('bad_timestamp', ['milliseconds', 'overflow', 'future'])
def test_invalid_vehicle_timestamp_is_skipped_without_breaking_api(tmp_path, bad_timestamp):
    import time

    now = int(time.time())
    values = {'milliseconds': now * 1000, 'overflow': 2**64 - 1, 'future': now + 120}
    app = create_app(Settings(
                         data_dir=tmp_path / 'app',
                         download_enabled=False,
                         sources={
                             **source_settings(),
                             "idsjmk": replace(
                                 source_settings()["idsjmk"],
                                 realtime_enabled=True,
                             ),
                         },
                     ))
    app.state.timetable.import_zip(archive(tmp_path / 'gtfs.zip'))
    feed = pb.FeedMessage()
    feed.header.gtfs_realtime_version = '2.0'
    feed.header.timestamp = now
    for name, trip_id, timestamp in [('bad', 'T', values[bad_timestamp]), ('good', 'N', now)]:
        entity = feed.entity.add()
        entity.id = name
        entity.vehicle.trip.trip_id = trip_id
        entity.vehicle.timestamp = timestamp
        entity.vehicle.position.latitude = 49
        entity.vehicle.position.longitude = 16
    app.state.realtime.ingest(feed.SerializeToString())
    with TestClient(app) as client:
        response = client.get(f'{JMK_API}/vehicles')
        assert response.status_code == 200
        assert [v['id'] for v in response.json()['vehicles']] == ['good']
    assert ('T', '') not in app.state.realtime.snapshot.vehicles


def test_conflicting_vehicle_stop_cannot_produce_delay(timetable):
    now = at('2026-10-11T14:03:00')
    rt = Realtime()
    rt.snapshot = vehicle_rt(now, stop='B')  # Sequence 1 is A, not B.
    row = board(timetable, stop='B', now=now.isoformat(), rt=rt)[0]
    assert row['source'] == 'schedule'
    assert row['delay_seconds'] is None


def test_sources_keep_timetables_and_statistics_separate(tmp_path):
    app = create_app(Settings(
                         data_dir=tmp_path / "data",
                         download_enabled=False,
                         sources={
                             **source_settings(),
                             "idsjmk": replace(
                                 source_settings()["idsjmk"],
                                 realtime_enabled=True,
                             ),
                             "bratislava": replace(
                                 source_settings()["bratislava"],
                                 enabled=True,
                             ),
                         },
                     ))
    bratislava_api = "/api/v1/sources/bratislava"
    header = ["trip_id", "start_time", "end_time", "headway_secs"]
    app.state.timetable.import_zip(archive(tmp_path / "jmk.zip"))
    timetable = app.state.sources["bratislava"].timetable
    bratislava_feed = archive(
        tmp_path / "bratislava.zip", timezone="Europe/Bratislava",
        stop_name="Hlavná stanica", frequencies=[header],
    )

    with TestClient(app) as client:
        assert client.get("/health/ready").status_code == 200
        assert client.get(f"{bratislava_api}/stops").status_code == 503
        assert client.get(f"{JMK_API}/stops/P").json()["name"] == "Nádraží"
        assert timetable.import_zip(bratislava_feed)
        sources = {source["id"]: source for source in client.get("/api/v1/sources").json()["sources"]}
        assert sources["idsjmk"]["ready"] and sources["bratislava"]["ready"]
        assert sources["idsjmk"]["realtime_enabled"] is True
        assert sources["bratislava"]["realtime_enabled"] is False
        assert sources["bratislava"]["timezone"] == "Europe/Bratislava"
        assert client.get(f"{bratislava_api}/stops/P").json()["name"] == "Hlavná stanica"
        assert client.get(f"{bratislava_api}/stops?query=hlavna").json()["stops"][0]["id"] == "P"
        trip = client.get(f"{bratislava_api}/trips/T", params={"service_date": "2026-10-11"}).json()
        assert trip["active"] and trip["realtime_enabled"] is False
        assert client.get(f"{JMK_API}/status").json()["instance_id"] != (
            client.get(f"{bratislava_api}/status").json()["instance_id"]
        )
        stats = client.get(f"{bratislava_api}/statistics").json()
        assert stats["timezone"] == "Europe/Bratislava"
        assert stats["totals"]["api"]["requests"] == 5
        assert client.get("/api/v1/stops").status_code == 404

    interval_feed = archive(
        tmp_path / "intervals.zip", timezone="Europe/Bratislava",
        frequencies=[header, ["T", "06:00:00", "08:00:00", 600]],
    )
    with pytest.raises(ValueError, match="Intervalové jízdní řády"):
        timetable.import_zip(interval_feed)
    assert timetable.search("Hlavná stanica")


def test_previous_cache_is_reimported_atomically_without_data_conversion(timetable, tmp_path):
    import sqlite3

    with sqlite3.connect(timetable.path) as db:
        db.execute("ALTER TABLE times DROP COLUMN stop_headsign")
        db.execute("UPDATE meta SET value='2' WHERE key='schema_version'")
    original = timetable.path.read_bytes()
    restored = Timetable(timetable.directory)
    assert not restored.ready and restored.metadata() == {}
    assert timetable.path.read_bytes() == original
    with pytest.raises(ValueError):
        restored.import_zip(archive(tmp_path / "broken.zip", invalid=True))
    assert timetable.path.read_bytes() == original
    assert restored.import_zip(archive(tmp_path / "current.zip"))
    assert restored.ready
    assert restored.metadata()["schema_version"] == SCHEMA_VERSION
    assert board(restored)[0]["bikes_allowed"] is True
    assert not restored.import_zip(tmp_path / "current.zip")


def test_stop_headsign_applies_to_one_stop_and_direction_filter(tmp_path):
    timetable = Timetable(tmp_path / "data")
    timetable.import_zip(archive(tmp_path / "feed.zip", stop_headsign="Jiný cíl"))
    assert 'Jiný cíl' in timetable.detail('P')['directions']
    now = at('2026-10-11T13:59:00')
    result = timetable.departures('P', Realtime(), now, direction='Jiný cíl')
    assert [row['trip_id'] for row in result['departures']] == ['T']
    assert result['departures'][0]['destination'] == 'Jiný cíl'
    trip = timetable.trip('T', now.date())
    assert trip['stops'][0]['destination'] == 'Jiný cíl'
    assert trip['stops'][1]['destination'] == 'Konečná'
    assert not timetable.departures('B', Realtime(), now, direction='Jiný cíl')['departures']


@pytest.mark.parametrize("enabled", [
    (), ("idsjmk",), ("bratislava",), ("olomouc",), ("presov",),
    ("idsjmk", "bratislava", "olomouc", "presov"),
])
def test_independent_source_enablement_and_readiness(tmp_path, enabled):
    defaults = source_settings()
    configured = {key: replace(value, enabled=key in enabled) for key, value in defaults.items()}
    app = create_app(Settings(data_dir=tmp_path / "data", download_enabled=not enabled, sources=configured))
    with TestClient(app) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 503
        assert [s["id"] for s in client.get("/api/v1/sources").json()["sources"]] == list(enabled)
        for source_id in defaults:
            status = client.get(f"/api/v1/sources/{source_id}/status")
            assert status.status_code == (200 if source_id in enabled else 404)
        for source_id in enabled:
            app.state.sources[source_id].timetable.import_zip(
                archive(
                    tmp_path / f"{source_id}.zip",
                    timezone=SOURCE_DEFINITIONS[source_id].timezone,
                )
            )
        assert client.get("/health/ready").status_code == (200 if enabled else 503)
        for source_id in enabled:
            assert client.get(f"/api/v1/sources/{source_id}/stops").status_code == 200


def test_olomouc_is_schedule_only_with_dpmo_attribution(tmp_path, monkeypatch):
    monkeypatch.setenv("IDSJMK_ENABLED", "false")
    monkeypatch.setenv("OLOMOUC_ENABLED", "true")
    monkeypatch.setenv("OLOMOUC_REALTIME_ENABLED", "true")
    app = create_app(Settings(data_dir=tmp_path / "data", download_enabled=False))
    app.state.sources["olomouc"].timetable.import_zip(archive(tmp_path / "feed.zip"))

    with TestClient(app) as client:
        source = next(s for s in client.get("/api/v1/sources").json()["sources"] if s["id"] == "olomouc")
        assert source["timezone"] == "Europe/Prague"
        assert source["realtime_enabled"] is False
        assert source["attribution"]["name"] == "Dopravní podnik města Olomouce, a.s."
        assert source["attribution"]["license"] == "Podmínky DPMO"

        board = client.get("/api/v1/sources/olomouc/stops/P/departures?realtime=true").json()
        assert board["realtime_enabled"] is False
        assert "alerts" not in board


def test_presov_standalone_platforms_and_scheduled_departure_keep_stable_keys(tmp_path, monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 21, 13, 14, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr("api.main.datetime", FixedDatetime)
    monkeypatch.setenv("IDSJMK_ENABLED", "false")
    monkeypatch.delenv("PRESOV_ENABLED", raising=False)
    assert not Settings().sources["presov"].enabled
    monkeypatch.setenv("PRESOV_ENABLED", "true")
    monkeypatch.setenv("PRESOV_REALTIME_ENABLED", "true")
    settings = Settings(data_dir=tmp_path / "data", download_enabled=False)
    app = create_app(settings)

    def write_feed(filename, other_departure):
        with zipfile.ZipFile(tmp_path / filename, "w") as feed:
            feed.writestr("agency.txt", "agency_timezone\nEurope/Bratislava\n")
            feed.writestr(
                "stops.txt",
                "stop_id,stop_code,stop_name,stop_lat,stop_lon,parent_station,platform_code\n"
                "35,,Železničná stanica,48.98430,21.24990,,1\n"
                "241,,Železničná stanica,48.98295,21.24990,,2\n"
                "250,,Záborské,48.94243,21.28776,,2\n",
            )
            feed.writestr("routes.txt", "route_id,route_short_name,route_long_name,route_type\nR,14,,3\n")
            feed.writestr(
                "trips.txt", "trip_id,route_id,service_id,trip_headsign\nA,R,PD,Záborské\nB,R,PD,Záborské\n",
            )
            feed.writestr(
                "stop_times.txt",
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                f"A,{other_departure},{other_departure},35,1\nA,14:29:00,14:29:00,250,2\n"
                "B,14:15:00,14:15:00,241,1\nB,14:26:00,14:26:00,250,2\n",
            )
            feed.writestr("calendar_dates.txt", "service_id,date,exception_type\nPD,20261221,1\n")
        return tmp_path / filename

    timetable = app.state.sources["presov"].timetable
    assert timetable.import_zip(write_feed("first.zip", "14:17:00"))
    prefix = "/api/v1/sources/presov"
    with TestClient(app) as client:
        source, = client.get("/api/v1/sources").json()["sources"]
        assert source["id"] == "presov" and source["name"] == "Prešov (MHD)"
        assert source["timezone"] == "Europe/Bratislava"
        assert source["realtime_enabled"] is False
        assert source["attribution"] == {
            "name": "Dopravný podnik mesta Prešov, akciová spoločnosť",
            "url": "https://www.arcgis.com/home/item.html?id=f1033ca6c2f4461d9aba285e1c7cb079",
            "license": "CC BY 4.0",
        }
        status = client.get(f"{prefix}/status").json()
        assert status["stop_identities"]["counts"]["new"] == 3
        hits = client.get(f"{prefix}/stops", params={"query": "zeleznicna stanica"}).json()["stops"]
        assert {(hit["id"], hit["platform"], hit["platforms"]) for hit in hits} == {
            ("35", "1", 0), ("241", "2", 0),
        }
        keys = {hit["platform"]: hit["stop_key"] for hit in hits}
        assert keys["1"] != keys["2"]

    assert timetable.import_zip(write_feed("second.zip", "14:18:00"))
    with TestClient(create_app(settings)) as client:
        updated = client.get(f"{prefix}/status").json()
        assert updated["instance_id"] == status["instance_id"]
        assert updated["stop_identities"]["revision"] == 2
        assert updated["stop_identities"]["counts"]["unchanged"] == 3
        hits = client.get(f"{prefix}/stops", params={"query": "zeleznicna stanica"}).json()["stops"]
        assert {hit["platform"]: hit["stop_key"] for hit in hits} == keys
        detail = client.get(f"{prefix}/stops/{keys['2']}").json()
        assert (detail["id"], detail["platform"], detail["platforms"]) == ("241", "2", [])
        assert detail["lines"] == ["14"] and detail["directions"] == ["Záborské"]
        resolved = client.get(f"{prefix}/stop-identities/resolve", params={
            "stop_id": "241", "name": "Železničná stanica · 2",
        }).json()
        assert resolved["stop_key"] == keys["2"]
        response = client.get(f"{prefix}/stops/{keys['2']}/departures", params={
            "realtime": "true", "line": "14", "direction": "Záborské",
        }).json()
        assert response["realtime_enabled"] is False
        assert "alerts" not in response
        row, = response["departures"]
        assert (row["stop_id"], row["stop_key"], row["platform"]) == ("241", keys["2"], "2")
        assert (row["line"], row["destination"], row["source"]) == ("14", "Záborské", "schedule")
        assert row["departure_time"] == row["scheduled_departure"] == "2026-12-21T14:15:00+01:00"
        assert "delay_seconds" not in row


def test_source_intervals_and_saved_data_are_independent(tmp_path, monkeypatch):
    monkeypatch.setenv('IDSJMK_GTFS_INTERVAL_SECONDS', '3600')
    monkeypatch.setenv('BRATISLAVA_GTFS_INTERVAL_SECONDS', '7200')
    monkeypatch.setenv('BRATISLAVA_ENABLED', 'true')
    settings = Settings(data_dir=tmp_path / 'data', download_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        identities = {}
        for source_id, interval in (('idsjmk', 3600), ('bratislava', 7200)):
            runtime = app.state.sources[source_id]
            runtime.timetable.import_zip(archive(
                tmp_path / f'{source_id}.zip',
                timezone='Europe/Bratislava' if source_id == 'bratislava' else 'Europe/Prague',
            ))
            runtime.statistics.record('gtfs', downloads=1)
            status = client.get(f'/api/v1/sources/{source_id}/status').json()
            assert status['downloads']['gtfs']['interval_seconds'] == interval
            identities[source_id] = status['instance_id']
    disabled = replace(settings, sources={key: replace(value, enabled=False)
                                         for key, value in settings.sources.items()})
    assert create_app(disabled).state.sources == {}
    with TestClient(create_app(settings)) as client:
        for source_id in identities:
            status = client.get(f'/api/v1/sources/{source_id}/status').json()
            assert status['ready'] and status['instance_id'] == identities[source_id]
            counters = client.get(f'/api/v1/sources/{source_id}/statistics/cumulative').json()
            assert counters['lifetime']['gtfs']['downloads'] == 1

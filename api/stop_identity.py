"""Source-local stop identities. The ledger travels with the atomically published schedule."""

import json
import math
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass

SCHEMA = """
CREATE TABLE stop_keys (stop_id TEXT PRIMARY KEY, stop_key TEXT NOT NULL UNIQUE);
CREATE TABLE stop_imports (
    revision INTEGER PRIMARY KEY, imported_at TEXT, valid_from TEXT, counts TEXT
);
CREATE TABLE stop_changes (
    revision INTEGER, kind TEXT, stop_key TEXT, stop_id TEXT, name TEXT, previous_id TEXT, candidates TEXT
);
"""
INDEXES = """
CREATE INDEX changes_id ON stop_changes(stop_id,stop_key);
CREATE INDEX changes_key ON stop_changes(stop_key,revision);
CREATE INDEX changes_revision ON stop_changes(revision,kind);
"""
KINDS = ("unchanged", "remapped", "renamed", "new", "retired", "merged", "split", "ambiguous", "reused")
MESSAGES = {
    "merged": "Zastávky se sloučily. Vyberte prosím zastávku nebo stanoviště znovu.",
    "split": "Zastávka se rozdělila. Vyberte prosím zastávku nebo stanoviště znovu.",
    "ambiguous": "Identitu zastávky nelze bezpečně určit. Vyberte ji prosím znovu.",
    "reused": "Toto ID patřilo více zastávkám. Vyberte prosím zastávku podle stop_key.",
    "retired": "Zastávka již není v jízdním řádu. Vyberte prosím jinou.",
    "unknown": "Zastávka není v dostupné historii. Vyberte ji prosím znovu.",
    "inactive": "Zastávka není v právě platném jízdním řádu.",
}


class StopIdentityError(Exception):
    def __init__(self, code, candidates=()):
        super().__init__(MESSAGES[code])
        self.code = code
        self.candidates = list(candidates)
        self.status = {"unknown": 404, "retired": 410}.get(code, 409)


@dataclass(frozen=True, slots=True)
class Place:
    id: str
    name: str
    lat: float
    lon: float
    parent: str
    platform: str
    kind: int

    def compatible(self, other):
        # A matching identifier is required separately. Geometry only vetoes doubtful continuity.
        if self.kind != other.kind:
            return False
        if self.platform and other.platform and self.platform != other.platform:
            return False
        meters = 111195 * math.hypot(
            self.lat - other.lat, (self.lon - other.lon) * math.cos(math.radians(self.lat))
        )
        return meters <= (150 if self.name.casefold() == other.name.casefold() else 35)


def places(db):
    return {row[0]: Place(*row) for row in db.execute(
        "SELECT id,name,lat,lon,parent,platform,kind FROM stops"
    )}


def check_archive(archive, db):
    """Reject an unrelated migration ZIP before adding any aliases to the journal."""
    old, new = places(archive), places(db)
    old = {k: v for k, v in old.items() if v.kind == 0}
    new = {k: v for k, v in new.items() if v.kind == 0}
    common = sum(old[k].compatible(new[k]) for k in old.keys() & new.keys())
    if 2 * common <= max(len(old), len(new)):
        raise ValueError("stop-history.zip nemá dost společných stanovišť se zdrojem")


def match_stops(old, new):
    """Match platforms first, then inspect the entire membership graph before assigning groups."""
    matched = {}
    issues = {}
    old_members = defaultdict(set)
    new_members = defaultdict(set)
    for stops, members in ((old, old_members), (new, new_members)):
        for place in stops.values():
            if place.kind == 0 and place.parent:
                members[place.parent].add(place.id)

    # For platforms with a changed ID require a unique platform code within the same
    # identified station. Never infer an identity just from a name and a distance.
    def platform_codes(stops):
        codes = defaultdict(list)
        for place in stops.values():
            if place.kind == 0 and place.parent and place.platform:
                codes[place.parent, place.platform].append(place.id)
        return codes

    old_codes, new_codes = platform_codes(old), platform_codes(new)
    for key, before in old.items():
        if before.kind == 1:
            continue
        if key in new:
            if before.compatible(new[key]):
                matched[key] = key
            else:
                issues[key] = ("ambiguous", [key])
            continue
        code = (before.parent, before.platform)
        candidates = new_codes.get(code, [])
        if not candidates:
            continue
        candidate = candidates[0]
        if (len(candidates) == len(old_codes[code]) == 1 and candidate not in old
                and before.compatible(new[candidate]) and before.parent in old and before.parent in new
                and old[before.parent].compatible(new[before.parent])):
            matched[key] = candidate
        else:
            issues[key] = ("ambiguous", candidates)

    successors = defaultdict(Counter)
    predecessors = defaultdict(set)
    for before, after in matched.items():
        parent, target = old[before].parent, new[after].parent
        if parent and target and old[before].kind == 0:
            successors[parent][target] += 1
            predecessors[target].add(parent)
    for key, before in old.items():
        if before.kind != 1:
            continue
        candidates = successors[key]
        if len(candidates) > 1:
            issues[key] = ("split", sorted(candidates))
        elif candidates:
            target, overlap = next(iter(candidates.items()))
            if len(predecessors[target]) > 1:
                issues[key] = ("merged", [target])
            elif (before.compatible(new[target]) and
                  (key == target or 2 * overlap > max(len(old_members[key]), len(new_members[target])))):
                matched[key] = target
            else:
                issues[key] = ("ambiguous", [target])
        elif key in new:
            if not old_members[key] and not new_members[key] and before.compatible(new[key]):
                matched[key] = key
            else:
                issues[key] = ("ambiguous", [key])
        elif old_members[key] & new.keys():
            targets = {new[p].parent for p in old_members[key] if p in new and new[p].parent}
            issues[key] = ("ambiguous", sorted(targets))
    return matched, issues


def build_identities(db, meta, previous=None, ledger=None):
    """Build mappings and the journal in an unpublished SQLite file."""
    db.executescript(SCHEMA)
    if ledger is not None:
        db.executemany("INSERT INTO stop_imports VALUES (?,?,?,?)",
                       ledger.execute("SELECT * FROM stop_imports"))
        db.executemany("INSERT INTO stop_changes VALUES (?,?,?,?,?,?,?)",
                       ledger.execute("SELECT * FROM stop_changes ORDER BY rowid"))
    old = places(previous) if previous is not None else {}
    old_keys = dict(previous.execute("SELECT stop_id,stop_key FROM stop_keys")) if old else {}
    new = places(db)
    if any(p.parent and (p.parent not in new or new[p.parent].kind != 1)
           for p in new.values() if p.kind == 0):
        raise ValueError("Stanoviště odkazuje na neplatnou zastávku GTFS")
    matched, issues = match_stops(old, new)
    keys = {target: old_keys[key] for key, target in matched.items()}
    for key in new.keys() - keys.keys():
        keys[key] = "sk_" + uuid.uuid4().hex
    db.executemany("INSERT INTO stop_keys VALUES (?,?)", keys.items())
    revision = db.execute(
        "INSERT INTO stop_imports(imported_at,valid_from) VALUES (?,?)",
        (meta["imported_at"], meta["valid_from"]),
    ).lastrowid
    counts = dict.fromkeys(KINDS, 0)
    changes = []

    def record(kind, place, stop_key, previous_id=None, candidates=()):
        counts[kind] += 1
        if kind == "unchanged":
            return
        related = [{"id": i, "stop_key": keys[i], "name": new[i].name} for i in candidates]
        changes.append((revision, kind, stop_key, place.id, place.name, previous_id,
                        json.dumps(related, ensure_ascii=False) if related else None))

    for key, target in matched.items():
        if key != target:
            kind = "remapped"
        elif old[key].name != new[target].name:
            kind = "renamed"
        else:
            kind = "unchanged"
        record(kind, new[target], keys[target], key)
    for key in sorted(old.keys() - matched.keys()):
        kind, candidates = issues.get(key, ("retired", []))
        record(kind, old[key], old_keys[key], candidates=candidates)
    for key in sorted(new.keys() - set(matched.values())):
        record("new", new[key], keys[key])
    # A raw ID can come back even after the original schedule has been pruned.
    # Report these collisions separately, alongside the normal lifecycle changes.
    if ledger is not None:
        for key in sorted(new):
            if old_keys.get(key) == keys[key]:
                continue
            if ledger.execute("SELECT 1 FROM stop_changes WHERE stop_id=? AND stop_key<>? LIMIT 1",
                              (key, keys[key])).fetchone():
                record("reused", new[key], keys[key], candidates=[key])
    db.executemany("INSERT INTO stop_changes VALUES (?,?,?,?,?,?,?)", changes)
    db.execute("UPDATE stop_imports SET counts=? WHERE revision=?", (json.dumps(counts), revision))
    db.executescript(INDEXES)
    meta["stop_identities"] = {
        "revision": revision, "counts": counts, "valid_from": meta["valid_from"],
        "imported_at": meta["imported_at"],
    }


def resolve(ledger, db, reference, expected_name=None):
    """Resolve a saved reference against one schedule, with collision checks across all imports."""
    keys = [r[0] for r in ledger.execute(
        "SELECT DISTINCT stop_key FROM stop_changes WHERE stop_id=?", (reference,)
    )]
    if keys and reference not in keys and ledger.execute(
        "SELECT 1 FROM stop_changes WHERE stop_key=?", (reference,)
    ).fetchone():
        keys.append(reference)
    if len(keys) > 1:
        candidates = [dict(r) for k in keys for r in db.execute(
            "SELECT s.id,s.name,k.stop_key FROM stop_keys k JOIN stops s ON s.id=k.stop_id "
            "WHERE k.stop_key=?", (k,)
        )]
        raise StopIdentityError("reused", candidates)
    key = keys[0] if keys else reference
    row = db.execute(
        "SELECT s.id,s.name,s.parent,s.platform,k.stop_key FROM stop_keys k JOIN stops s ON s.id=k.stop_id "
        "WHERE k.stop_key=?", (key,)
    ).fetchone()
    if row:
        if expected_name:
            # Saved HA labels may include a platform code and/or a duplicate's raw ID.
            labels = set()
            refs = [key]
            if row["parent"]:
                refs.extend(r[0] for r in db.execute(
                    "SELECT stop_key FROM stop_keys WHERE stop_id=?", (row["parent"],)
                ))
            for ref in refs:
                for name, raw in ledger.execute(
                    "SELECT DISTINCT name,stop_id FROM stop_changes WHERE stop_key=?", (ref,)
                ):
                    labels.update((name, f"{name} · {raw}"))
                    if ref == key and row["platform"]:
                        title = f"{name} · {row['platform']}"
                        labels.update((title, f"{title} · {raw}"))
            if expected_name not in labels:
                raise StopIdentityError("ambiguous")
        return dict(row)
    change = db.execute(
        "SELECT kind,candidates FROM stop_changes WHERE stop_key=? ORDER BY revision DESC LIMIT 1", (key,)
    ).fetchone()
    if change and change["kind"] in MESSAGES:
        raise StopIdentityError(change["kind"], json.loads(change["candidates"] or "[]"))
    if keys or ledger.execute("SELECT 1 FROM stop_changes WHERE stop_key=?", (key,)).fetchone():
        raise StopIdentityError("inactive")
    raise StopIdentityError("unknown")


def diagnostics(db, revision, kind, stop_key, stop_id, offset, limit):
    if revision is None and not (stop_key or stop_id):
        revision = db.execute("SELECT MAX(revision) FROM stop_imports").fetchone()[0]
    where, args = [], []
    if revision is not None:
        where.append("revision=?")
        args.append(revision)
    if kind:
        where.append("kind=?")
        args.append(kind)
    if stop_key:
        where.append("stop_key=?")
        args.append(stop_key)
    if stop_id:
        where.append("stop_key IN (SELECT stop_key FROM stop_changes WHERE stop_id=?)")
        args.append(stop_id)
    query = " FROM stop_changes JOIN stop_imports USING(revision) WHERE " + " AND ".join(where)
    total = db.execute("SELECT COUNT(*)" + query, args).fetchone()[0]
    rows = db.execute(
        "SELECT revision,imported_at,valid_from,kind,stop_key,stop_id,name,previous_id,candidates"
        + query + " ORDER BY revision DESC,stop_changes.rowid LIMIT ? OFFSET ?", [*args, limit, offset],
    )
    changes = [{**dict(row), "candidates": json.loads(row["candidates"] or "[]")} for row in rows]
    summary = db.execute("SELECT counts FROM stop_imports WHERE revision=?", (revision,)).fetchone()
    return {"revision": revision, "counts": json.loads(summary[0]) if summary else None,
            "total": total, "changes": changes}

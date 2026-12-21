"""Source-local stop history, service-day resolution and atomic publication."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from threading import Event

import pytest
from fastapi.testclient import TestClient
from google.transit import gtfs_realtime_pb2 as pb
from test_alerts import feed
from test_api import JMK_API, archive, at, vehicle_rt

from api import stop_identity
from api.config import Settings, source_settings
from api.gtfs import SCHEMA_VERSION, Timetable
from api.main import create_app
from api.models import MapSelection
from api.realtime import Realtime
from api.vehicle_map import map_stops, map_vehicles

NEBOVIDY = "Nebovidy, u kostela"
OLD, NEW = "U15118N1863", "U15118N1866"


def station(group, platforms, name=NEBOVIDY, lat=49):
    return [
        [group, name, lat, 16, "", 1, ""],
        *[[p, name, lat, 16, group, 0, str(i)] for i, p in enumerate(platforms, 1)],
    ]


def nebovidy(group=OLD):
    return station(group, ["U15118Z1", "U15118Z2"])


@pytest.fixture
def hub(tmp_path, monkeypatch):
    class Clock(datetime):
        observed = at("2026-10-11T13:59:00")

        @classmethod
        def now(cls, tz=None):
            return cls.observed.astimezone(tz)

    monkeypatch.setattr("api.main.datetime", Clock)
    app = create_app(Settings(data_dir=tmp_path / "data", download_enabled=False))
    with TestClient(app) as client:
        yield client, app.state.timetable, Clock


@pytest.mark.parametrize("old,new,name,platforms", [
    (OLD, NEW, NEBOVIDY, ["U15118Z1", "U15118Z2"]),
    ("U1423N2905", "U1423N2903", "Brno, Náměstí Svobody", ["U1423Z1", "U1423Z2"]),
])
def test_renumbered_groups_and_alias_chain(hub, tmp_path, old, new, name, platforms):
    client, table, clock = hub
    for i, group in enumerate(["first", old, new]):
        table.import_zip(archive(tmp_path / "feed.zip", stop_rows=station(group, platforms, name)))
        hit, = client.get(f"{JMK_API}/stops", params={"query": name}).json()["stops"]
        assert hit["id"] == group
        detail = client.get(f"{JMK_API}/stops/{hit['stop_key']}").json()
        keys = {p["id"]: p["stop_key"] for p in detail["platforms"]}
        if not i:
            key, original = hit["stop_key"], keys
        assert hit["stop_key"] == key and keys == original and list(keys) == platforms
    for ref in [key, "first", old, new, original[platforms[0]]]:
        result = client.get(f"{JMK_API}/stops/{ref}/departures", params={
            "direction": "Konečná", "line": "501", "horizon": 60,
        }).json()
        row, = result["departures"]
        assert (row["stop_id"], row["stop_key"]) == (platforms[0], original[platforms[0]])
        assert result["stop"]["id"] == (platforms[0] if ref == original[platforms[0]] else new)
    assert client.get(f"{JMK_API}/stops/{old}/departures?line=150").json()["departures"] == []
    resolver = f"{JMK_API}/stop-identities/resolve"
    saved = client.get(resolver, params={"stop_id": old, "name": name}).json()
    assert saved["id"] == new and saved["stop_key"] == key
    assert client.get(resolver, params={"stop_id": old, "name": "Jinde"}).status_code == 409
    summary = client.get(f"{JMK_API}/status").json()["stop_identities"]
    assert summary["counts"]["remapped"] == 1 and summary["revision"] == 3
    assert client.get(f"{JMK_API}/statistics").json()["stop_identities"] == summary
    log = f"{JMK_API}/stop-identities"
    history = client.get(log, params={"stop_key": key, "offset": 1, "limit": 1}).json()
    assert history["total"] == 3 and history["changes"][0]["previous_id"] == "first"
    assert client.get(log + "?revision=2&kind=remapped").json()["changes"][0]["stop_id"] == old
    assert client.get(log + "?kind=wrong").status_code == 422
    assert Timetable(table.directory).detail("first")["stop_key"] == key


@pytest.mark.parametrize("split", [False, True])
def test_znojmo_requires_confirmed_selection_after_merge_or_split(hub, tmp_path, split):
    client, table, _ = hub
    a, b, union = "U18042N2491", "U18042N2827", "U18042N2496"
    first, second = ["U18042Z81", "U18042Z82"], ["U18042Z1", "U18042Z2"]
    separate = station(a, first, "U Sirotčince") + station(b, second, "K Sirotčinci")
    # Keep the platform codes unchanged when grouping the same four platforms.
    merged = station(union, [], "K Sirotčinci") + [
        [r[0], r[1], 49, 16, union, 0, r[6]] for r in separate if r[5] == 0
    ]
    before, after = (merged, separate) if split else (separate, merged)
    old_ids, new_ids = ([union], [a, b]) if split else ([a, b], [union])
    table.import_zip(archive(tmp_path / "old.zip", stop_rows=before))
    keys = [table.resolve_stop(raw)["stop_key"] for raw in old_ids]
    platform = table.resolve_stop(first[0])["stop_key"]
    table.import_zip(archive(tmp_path / "new.zip", stop_rows=after))
    kind = "split" if split else "merged"
    for ref in keys + old_ids:
        response = client.get(f"{JMK_API}/stops/{ref}/departures")
        assert response.status_code == 409 and response.json()["code"] == kind
        assert {candidate["id"] for candidate in response.json()["candidates"]} == set(new_ids)
    assert table.detail(platform)["parent"] == new_ids[0]
    changes = client.get(f"{JMK_API}/stop-identities?kind={kind}").json()
    assert changes["total"] == changes["counts"][kind] == len(old_ids)
    candidate = changes["changes"][0]["candidates"][0]
    assert client.get(f"{JMK_API}/stops/{candidate['stop_key']}").json()["id"] == candidate["id"]


def test_recycled_current_id_does_not_redirect_a_legacy_request(hub, tmp_path):
    client, table, _ = hub
    table.import_zip(archive(tmp_path / "old.zip", stop_rows=nebovidy()))
    original = table.detail(OLD)["stop_key"]
    rows = nebovidy(NEW) + station(OLD, ["other"], "Jiná zastávka", 50)
    table.import_zip(archive(tmp_path / "new.zip", stop_rows=rows))
    assert table.detail(original)["id"] == NEW
    other = table.search("Jiná")[0]["stop_key"]
    assert other != original and table.detail(other)["id"] == OLD
    for suffix in ("", "/departures"):
        response = client.get(f"{JMK_API}/stops/{OLD}{suffix}")
        assert response.status_code == 409 and response.json()["code"] == "reused"
    assert client.get(f"{JMK_API}/stop-identities?kind=reused").json()["total"] == 1
    records = client.get(f"{JMK_API}/stop-identities?stop_id={OLD}").json()["changes"]
    assert {c["stop_key"] for c in records} == {original, other}
    assert any(c["previous_id"] == OLD and c["stop_id"] == NEW for c in records)
    assert not table.import_zip(tmp_path / "new.zip")
    assert table.metadata()["stop_identities"]["revision"] == 2


def test_retired_reappearing_and_renamed_stops(hub, tmp_path):
    client, table, _ = hub
    table.import_zip(archive(tmp_path / "old.zip", stop_rows=nebovidy()))
    old_key = table.detail(OLD)["stop_key"]
    renamed = station(OLD, ["U15118Z1", "U15118Z2"], "Nový název")
    table.import_zip(archive(tmp_path / "rename.zip", stop_rows=renamed))
    assert table.resolve_stop(OLD, expected_name=NEBOVIDY)["stop_key"] == old_key
    assert table.metadata()["stop_identities"]["counts"]["renamed"] == 3
    # Neither a name, coordinates nor a KORDIS prefix alone identifies a stop.
    table.import_zip(archive(tmp_path / "different.zip", stop_rows=station(NEW, ["X"], "Nový název")))
    assert client.get(f"{JMK_API}/stops/{old_key}").status_code == 410
    assert client.get(f"{JMK_API}/stops/{OLD}/departures").json()["code"] == "retired"
    assert client.get(f"{JMK_API}/stops/missing").status_code == 404
    table.import_zip(archive(tmp_path / "again.zip", stop_rows=nebovidy()))
    assert client.get(f"{JMK_API}/stops/{OLD}").json()["code"] == "reused"
    assert table.search("Nebovidy")[0]["stop_key"] != old_key


def test_insufficient_evidence_and_unrelated_station_reusing_platform_id(hub, tmp_path):
    client, table, _ = hub
    table.import_zip(archive(tmp_path / "a.zip", stop_rows=nebovidy()))
    key = table.detail("U15118Z2")["stop_key"]
    partial = station(NEW, ["U15118Z1", "unmatched"])
    partial += station("unrelated", ["U15118Z2"], "Vzdálená zastávka", lat=50)
    table.import_zip(archive(tmp_path / "b.zip", stop_rows=partial))
    for ref in (OLD, key):
        response = client.get(f"{JMK_API}/stops/{ref}")
        assert response.status_code == 409 and response.json()["code"] == "ambiguous"
    assert client.get(f"{JMK_API}/stops/U15118Z2").json()["code"] == "reused"


def test_realtime_and_alerts_use_correct_platform_for_the_service_day(hub, tmp_path):
    client, table, clock = hub
    table.import_zip(archive(tmp_path / "a.zip", stop_rows=nebovidy()))
    group = table.detail(OLD)["stop_key"]
    key = table.detail("U15118Z1")["stop_key"]
    table.import_zip(archive(tmp_path / "b.zip", feed_start="20261011", line="502",
                             stop_rows=station(OLD, ["changed", "U15118Z2"])))
    clock.observed = at("2026-10-10T14:00:00")
    status = client.get(f"{JMK_API}/status").json()
    assert status["schedule"]["stop_identities"]["revision"] == 1
    assert status["stop_identities"]["revision"] == 2
    clock.observed = at("2026-10-11T00:59:00")
    board = client.get(f"{JMK_API}/stops/{key}/departures?horizon=900").json()
    assert [(d["stop_id"], d["line"], d["stop_key"]) for d in board["departures"]] == [
        ("U15118Z1", "501", key), ("changed", "502", key),
    ]
    now = at("2026-10-11T14:03:00")
    rt = Realtime()
    alerts = feed(route=None, stop="changed")
    alerts.header.timestamp = int(now.timestamp())
    rt.ingest(alerts.SerializeToString())
    snapshot = vehicle_rt(now, stop="changed")
    rt.snapshot.vehicles.update(snapshot.vehicles)
    update = pb.TripUpdate(timestamp=int(now.timestamp()))
    update.trip.trip_id = "T"
    update.stop_time_update.add(stop_id="changed").departure.delay = 240
    rt.snapshot.updates[("T", "")] = update
    board = table.departures(group, rt, now, line="502", horizon=20, include_alerts=True)
    row, = board["departures"]
    assert (row["source"], row["stop_id"], row["stop_key"]) == ("trip_update", "changed", key)
    selector, = board["alerts"][0]["affected_entities"]
    assert selector["stop_id"] == "changed" and selector["stop_key"] == key
    trip = table.trip("T", now.date())["stops"][0]
    assert (trip["stop_id"], trip["stop_key"]) == ("changed", key)
    routes = [MapSelection(route_id="R")]
    assert any(s["stop_key"] == key and s["stop_id"] == "changed"
               for s in map_stops(table, routes)["stops"])
    current = map_vehicles(table, rt, routes, True, now)["vehicles"][0]["current_stop"]
    assert (current["stop_key"], current["stop_id"]) == (key, "changed")
    table.prune_history(at("2026-10-17T14:00"))
    assert not list(table.directory.glob("schedule-history-*"))
    assert Timetable(table.directory).detail("U15118Z1")["stop_key"] == key


def test_removed_stop_keeps_its_last_overnight_departure(hub, tmp_path):
    client, table, clock = hub
    table.import_zip(archive(tmp_path / "old.zip", stop_rows=nebovidy()))
    key = table.detail(OLD)["stop_key"]
    table.import_zip(archive(tmp_path / "new.zip", feed_start="20261011"))
    clock.observed = at("2026-10-11T00:59:00")
    assert client.get(f"{JMK_API}/stops/{key}").json()["id"] == OLD
    assert client.get(f"{JMK_API}/stop-identities/resolve?stop_id={OLD}").json()["stop_key"] == key
    for ref in (OLD, key):
        row, = client.get(f"{JMK_API}/stops/{ref}/departures").json()["departures"]
        assert row["trip_id"] == "N" and row["service_date"] == "2026-10-10"
    clock.observed = at("2026-10-11T01:06:00")
    assert client.get(f"{JMK_API}/stops/{key}/departures").status_code == 410


def test_sources_never_share_identities(tmp_path):
    sources = {k: replace(v, enabled=True) for k, v in source_settings().items()}
    settings = Settings(data_dir=tmp_path / "db", sources=sources, download_enabled=False)
    app = create_app(settings)
    keys = {}
    for source, runtime in app.state.sources.items():
        t = runtime.timetable
        for group in (OLD, NEW):
            t.import_zip(archive(tmp_path / "current.zip", timezone=t.tz.key, stop_rows=nebovidy(group)))
        keys[source] = t.resolve_stop(OLD)["stop_key"]
    assert keys.keys() == sources.keys()
    assert len(set(keys.values())) == len(keys)
    with TestClient(create_app(settings)) as client:
        for source, key in keys.items():
            url = f"/api/v1/sources/{source}/stops/"
            assert client.get(url + key).json()["id"] == NEW
            foreign = next(k for k in keys.values() if k != key)
            assert client.get(url + foreign).status_code == 404


def _strip_identities(path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            DROP TABLE stop_keys;
            DROP TABLE stop_changes;
            DROP TABLE stop_imports;
            DELETE FROM meta WHERE key='stop_identities';
            UPDATE meta SET value='3' WHERE key='schema_version';
        """)


def test_v3_with_optional_archive_recovers_aliases_without_installing_old_calendar(tmp_path):
    table = Timetable(tmp_path / "source")
    table.import_zip(archive(tmp_path / "current.zip", stop_rows=nebovidy(NEW), feed_start="20261011"))
    digest = table.download_identity()
    _strip_identities(table.path)
    history = table.directory / "stop-history.zip"
    archive(history, stop_rows=nebovidy(), feed_start="20261012")
    with pytest.raises(ValueError, match="starší"):
        Timetable(table.directory)
    archive(history, stop_rows=station("other", ["X", "Y"], lat=50))
    with pytest.raises(ValueError, match="společných"):
        Timetable(table.directory)
    assert table.metadata()["schema_version"] == 3
    archive(history, stop_rows=nebovidy())
    migrated = Timetable(table.directory)
    assert migrated.resolve_stop(OLD)["id"] == NEW
    assert migrated.download_identity() == digest
    assert migrated.metadata()["valid_from"] == "20261011"
    assert not list(table.directory.glob("schedule-history-*"))
    assert not migrated.departures(OLD, Realtime(), at("2026-10-10T13:59"), horizon=30)["departures"]
    history.write_bytes(b"ignored after migration")
    assert Timetable(table.directory).resolve_stop(OLD)["id"] == NEW


def test_v3_migration_including_retained_schedules_and_restart(tmp_path):
    table = Timetable(tmp_path / "db")
    table.import_zip(archive(tmp_path / "a.zip", stop_rows=nebovidy()))
    table.import_zip(archive(tmp_path / "b.zip", feed_start="20261011", stop_rows=nebovidy(NEW)))
    digest = table.download_identity()
    for path in table.directory.glob("schedule*.sqlite3"):
        _strip_identities(path)
    migrated = Timetable(table.directory)
    assert migrated.metadata()["schema_version"] == SCHEMA_VERSION
    assert migrated.download_identity() == digest
    key = migrated.detail(OLD, at("2026-10-10").date())["stop_key"]
    assert Timetable(table.directory).detail(key, at("2026-10-11").date())["id"] == NEW
    with closing(sqlite3.connect(migrated.path)) as db:
        db.execute("DELETE FROM stop_keys WHERE stop_id=?", (NEW,))
        db.commit()
    with pytest.raises(ValueError, match="Neúplná historie"):
        Timetable(table.directory)


def test_atomic_import_readers_and_failed_publication(hub, tmp_path, monkeypatch):
    client, table, _ = hub
    table.import_zip(archive(tmp_path / "a.zip", stop_rows=nebovidy()))
    key = table.detail(OLD)["stop_key"]
    path = archive(tmp_path / "b.zip", stop_rows=nebovidy(NEW), line="502", feed_start="20261011")
    before = table.metadata()
    with monkeypatch.context() as m:
        def fail(*args):
            raise OSError("disk full")
        m.setattr("api.gtfs.os.replace", fail)
        with pytest.raises(OSError):
            table.import_zip(path)
    assert table.metadata() == before and not list(table.directory.glob("schedule-history-*"))
    invalid = nebovidy()
    invalid[1][4] = "unknown"
    with pytest.raises(ValueError):
        table.import_zip(archive(tmp_path / "bad.zip", stop_rows=invalid))
    assert table.metadata() == before and not list(table.directory.glob("*.tmp"))
    started, resume = Event(), Event()
    original = stop_identity.build_identities

    def pause(*args):
        original(*args)
        started.set()
        assert resume.wait(10)

    monkeypatch.setattr(stop_identity, "build_identities", pause)
    with ThreadPoolExecutor(max_workers=5) as pool, table.snapshots() as pinned:
        future = pool.submit(table.import_zip, path)
        try:
            assert started.wait(10)
            requests = [pool.submit(client.get, f"{JMK_API}/stops/{ref}/departures")
                        for ref in [key, OLD, key, OLD]]
            for request in requests:
                board = request.result(timeout=5).json()
                assert board["stop"]["id"] == OLD and board["departures"][0]["line"] == "501"
        finally:
            resume.set()
        assert future.result(timeout=5)
        assert stop_identity.resolve(pinned[0].db, pinned[0].db, key)["id"] == OLD
        board = client.get(f"{JMK_API}/stops/{OLD}/departures").json()
        assert board["stop"]["id"] == NEW and board["departures"][0]["line"] == "502"

"""Check a running API/web pair and optionally verify persistent identity after restart."""

import argparse
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--url", default="http://127.0.0.1:8090")
parser.add_argument("--state", type=Path)
parser.add_argument("--source", choices=("idsjmk", "bratislava", "olomouc", "presov"), default="idsjmk")
parser.add_argument("--query", default="Nebovidy")
parser.add_argument("--verify-state", action="store_true")
parser.add_argument("--api-only", action="store_true")
parser.add_argument("--timeout", type=int, default=240)
args = parser.parse_args()
base = args.url.rstrip("/")
prefix = f"/api/v1/sources/{args.source}/"


def get(path):
    with urllib.request.urlopen(base + path, timeout=15) as response:
        return response.read()


def api(path):
    return json.loads(get(prefix + path))


for attempt in range(max(1, args.timeout // 2)):
    try:
        status = api("status")
        if status["ready"]:
            break
    except (OSError, ValueError, urllib.error.HTTPError):
        pass
    time.sleep(2)
else:
    raise SystemExit("API nebylo připravené do časového limitu")

stops = api("stops?query=" + urllib.parse.quote(args.query))["stops"]
assert stops, "Vyhledání zastávky nevrátilo data"
key = stops[0]["stop_key"]
stop = api("stops/" + urllib.parse.quote(key, safe=""))
assert stop["stop_key"] == key
path = "stops/" + urllib.parse.quote(key, safe="") + "/departures"
board = api(path + "?limit=3")
assert board["stop"]["id"] == stop["id"]
assert board["stop"]["stop_key"] == key
assert status["stop_identities"]["revision"] == api("stop-identities?limit=1")["revision"]
assert board["previous_departures"] == []
assert len(board["departures"]) <= 3
with_previous = api(path + "?limit=3&previous_limit=1")
assert len(with_previous["previous_departures"]) <= 1
for row in board["departures"]:
    trip = api(
        "trips/" + urllib.parse.quote(row["trip_id"], safe="") + "?service_date=" + row["service_date"]
    )
    assert trip["active"] and any(
        s["stop_key"] == row["stop_key"] and s["stop_id"] == row["stop_id"] for s in trip["stops"]
    )
routes = api("map/routes")["routes"]
route = next(r for r in routes if r["directions"])
request = urllib.request.Request(
    base + prefix + "map/stops",
    data=json.dumps([{"route_id": route["id"], "direction": "*"}]).encode(),
    headers={"Content-Type": "application/json"},
)
with urllib.request.urlopen(request, timeout=15) as response:
    map_stops = json.load(response)["stops"]
assert map_stops, "Mapa nevrátila zastávky vybrané linky"
assert all(s["route_id"] == route["id"] and s["stop_key"] for s in map_stops)
assert json.loads(get("/openapi.json"))["info"]["version"] == status["version"]
assert b"swagger" in get("/docs").lower()
if not args.api_only:
    html = get("/").decode()
    assert "Odjezdy" in html and "API URL / JSON" in html
snapshot = {
    "source_id": args.source,
    "instance_id": status["instance_id"],
    "stop_key": key,
    "schema_version": status["schedule"]["schema_version"],
}
if args.state:
    if args.verify_state:
        assert snapshot == json.loads(args.state.read_text()), "Identita nebo schéma se po restartu změnily"
    else:
        args.state.write_text(json.dumps(snapshot))
print(
    json.dumps(
        {
            "ok": True,
            "source_id": args.source,
            "version": status["version"],
            "stops": len(stops),
            "departures": len(board["departures"]),
            "map_stops": len(map_stops),
            "realtime_enabled": status["realtime"]["enabled"],
            "realtime_stale": status["realtime"].get("stale"),
            "persistent_identity_verified": args.verify_state,
        },
        ensure_ascii=False,
    )
)

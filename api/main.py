import asyncio
import hashlib
import logging
import time
import uuid
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from datetime import date as Date
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from starlette.datastructures import State

from .config import Settings
from .demand import RealtimeDemand
from .downloads import SourceDownloader, source_key
from .gtfs import TZ, Timetable, iso
from .models import DepartureBoard, MapSelection
from .realtime import Realtime
from .statistics import Statistics, StatisticsMiddleware
from .vehicle_map import catalogue, map_stops, map_vehicles

LOG = logging.getLogger("gtfs_hub")


API_VERSION = "0.2.0"
API_PREFIX = "/api/v1"
SOURCE_PREFIX = f"{API_PREFIX}/sources"
BRATISLAVA_GTFS = (
    "https://www.arcgis.com/sharing/rest/content/items/aba12fd2cbac4843bc7406151bc66106/data"
)


def source_routes(settings, tz, prefix):
    timetable = Timetable(settings.data_dir, tz)
    realtime = Realtime(settings.realtime_max_age)
    schedule_only = Realtime(settings.realtime_max_age)
    demand = RealtimeDemand(
        enabled=settings.download_enabled and settings.realtime_enabled,
        interval=settings.realtime_interval,
        idle_timeout=settings.realtime_idle_timeout,
        cooldown=lambda: downloader.remaining("realtime", settings.realtime_url, rt_identity),
    )
    state = {"importing": False, "gtfs_last_checked": None, "gtfs_error": None, "realtime_error": None}
    id_file = timetable.directory / "instance-id"
    if not id_file.exists():
        id_file.write_text(str(uuid.uuid4()))
    instance_id = id_file.read_text().strip()

    statistics = Statistics(timetable.directory, tz)
    downloader = SourceDownloader(statistics)
    rt_cache = timetable.directory / "realtime-cache.dat"
    rt_identity = None
    rt_state = statistics.source_state("realtime")
    if (
        settings.realtime_enabled
        and rt_cache.exists()
        and rt_state.get("url_key") == source_key(settings.realtime_url)
    ):
        try:
            data = rt_cache.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if digest == rt_state.get("cache_identity"):
                realtime.ingest(data)
                rt_identity = digest
        except Exception:
            LOG.warning("Uložený realtime nelze obnovit; bude stažen znovu")
    gtfs_state = statistics.source_state("gtfs")
    if gtfs_state.get("url_key") == source_key(settings.gtfs_url):
        state.update(gtfs_last_checked=gtfs_state.get("last_checked_at"),
                     gtfs_error=gtfs_state.get("last_error"))
    if settings.realtime_enabled and rt_state.get("url_key") == source_key(settings.realtime_url):
        state["realtime_error"] = rt_state.get("last_error")

    async def accept_static(target):
        state["importing"] = True
        try:
            await asyncio.to_thread(timetable.import_zip, target)
            return timetable.metadata()["sha256"]
        finally:
            state["importing"] = False

    async def accept_realtime(target):
        nonlocal rt_identity
        def parse():
            data = target.read_bytes()
            candidate = realtime.frozen()
            candidate.ingest(data)
            return candidate.snapshot, hashlib.sha256(data).hexdigest()

        snapshot, identity = await asyncio.to_thread(parse)
        target.replace(rt_cache)
        realtime.snapshot = snapshot
        rt_identity = identity
        return rt_identity

    async def static_loop(client):
        while True:
            delay = downloader.remaining("gtfs", settings.gtfs_url, timetable.metadata().get("sha256"))
            if delay > 0:
                await asyncio.sleep(delay)
            try:
                await downloader.update(
                    client,
                    "gtfs",
                    settings.gtfs_url,
                    timetable.directory / "gtfs-download.tmp",
                    100 * 1024 * 1024,
                    lambda: timetable.metadata().get("sha256"),
                    accept_static,
                    interval=settings.gtfs_interval,
                )
                state.update(gtfs_last_checked=iso(time.time(), tz), gtfs_error=None)
            except Exception as exc:
                state["gtfs_error"] = type(exc).__name__
                LOG.warning("Import GTFS selhal: %s", type(exc).__name__)
            # The persistent source deadline also survives application restarts.
            await asyncio.sleep(max(1, downloader.remaining(
                "gtfs", settings.gtfs_url, timetable.metadata().get("sha256")
            )))

    async def realtime_loop(client):
        async def update():
            try:
                await downloader.update(
                    client,
                    "realtime",
                    settings.realtime_url,
                    timetable.directory / "rt-download.tmp",
                    20 * 1024 * 1024,
                    lambda: rt_identity,
                    accept_realtime,
                    interval=settings.realtime_interval,
                )
                state["realtime_error"] = None
                return True
            except Exception as exc:
                state["realtime_error"] = type(exc).__name__
                LOG.warning("Aktualizace realtime selhala: %s", type(exc).__name__)
                return False
        await demand.run(update)

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(
            timeout=60,
            follow_redirects=True,
            headers={"User-Agent": f"GTFS-Hub-CZ-SK/{API_VERSION} (github.com/CooLajz/gtfs-hub-cz-sk)"},
        ) as client:
            tasks = (
                [
                    asyncio.create_task(f(client))
                    for f in ((static_loop, realtime_loop) if settings.realtime_enabled else (static_loop,))
                ]
                if settings.download_enabled
                else []
            )
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    router = APIRouter(prefix=prefix)
    runtime = State({
        "statistics": statistics,
        "timetable": timetable,
        "realtime": realtime,
        "realtime_demand": demand,
    })

    def ready():
        if not timetable.ready:
            raise HTTPException(
                503, "Jízdní řády se připravují. Zkuste to za chvíli.", headers={"Retry-After": "30"}
            )

    def readiness():
        ready()
        return {"status": "ready"}

    def source_status():
        sources = statistics.public_sources()
        for name, enabled, interval in (
            ("gtfs", settings.download_enabled, settings.gtfs_interval),
            ("realtime", settings.download_enabled and settings.realtime_enabled, settings.realtime_interval),
        ):
            sources[name].update(enabled=enabled, interval_seconds=interval)
        return sources

    @router.get("/statistics/cumulative")
    def cumulative_statistics():
        return {**statistics.cumulative(), "instance_id": instance_id}

    @router.get("/statistics")
    def statistics_view(
        period: Literal["day", "month", "year"] = "day",
        date: Date | None = Query(None, description="Datum ve zvoleném období v časovém pásmu zdroje."),
    ):
        anchor = date or datetime.now(tz).date()
        if not 2000 <= anchor.year <= 2099:
            raise HTTPException(422, "Datum musí být v letech 2000–2099")
        result = statistics.snapshot(period, anchor)
        result["sources"] = source_status()
        return result

    @router.get("/status")
    def status():
        meta = timetable.metadata()
        valid_to = meta.get("valid_to")
        return {
            "version": API_VERSION,
            "instance_id": instance_id,
            "ready": timetable.ready,
            **state,
            "schedule": meta,
            "downloads": source_status(),
            "schedule_expired": bool(valid_to and valid_to < datetime.now(tz).strftime("%Y%m%d")),
            "realtime": {
                "enabled": True,
                "download_state": demand.status,
                "idle_timeout_seconds": settings.realtime_idle_timeout,
                "last_requested_at": iso(demand.last_requested_at, tz) if demand.last_requested_at else None,
                "updated_at": iso(realtime.snapshot.timestamp, tz) if realtime.snapshot.timestamp else None,
                "stale": not realtime.fresh(realtime.snapshot.timestamp, time.time()),
                "vehicles": len(realtime.snapshot.vehicles),
                "trip_updates": len(realtime.snapshot.updates),
            }
            if settings.realtime_enabled
            else {"enabled": False},
        }

    @router.get("/stops")
    def stops(query: str = Query("", max_length=100), limit: int = Query(20, ge=1, le=100)):
        ready()
        return {"stops": timetable.search(query.strip(), limit)}

    @router.get("/stops/{stop_id}")
    def stop_detail(stop_id: str):
        ready()
        return timetable.detail(stop_id)

    @router.get(
        "/stops/{stop_id}/departures", response_model=DepartureBoard, response_model_exclude_unset=True
    )
    async def departures(
        stop_id: str,
        include_realtime: bool = Query(True, alias="realtime"),
        limit: int = Query(10, ge=1, le=100),
        horizon: int = Query(1440, ge=1, le=2880),
        line: str | None = Query(None, max_length=50),
        direction: str | None = Query(None, max_length=200),
        previous_limit: int = Query(
            0,
            ge=0,
            le=10,
            description="Počet minulých odjezdů za posledních 24 hodin v poli previous_departures.",
        ),
    ):
        ready()
        use_realtime = settings.realtime_enabled and include_realtime
        if use_realtime:
            # Reject an unknown stop before extending the download activity window.
            await asyncio.to_thread(timetable.validate_stop, stop_id)
            await demand.request(wait=not realtime.fresh(realtime.snapshot.timestamp, time.time()))
        view = realtime.frozen() if use_realtime else schedule_only
        now = datetime.now(tz)
        result = await asyncio.to_thread(
            timetable.departures,
            stop_id,
            view,
            now,
            limit,
            horizon,
            line,
            direction,
            previous_limit,
        )
        result["realtime_enabled"] = use_realtime
        if use_realtime:
            result.update(await asyncio.to_thread(
                timetable.board_alerts, stop_id, view, now, line, direction
            ))
            result["realtime_stale"] = not view.fresh(view.snapshot.timestamp, now.timestamp())
        else:
            for row in result["departures"] + result["previous_departures"]:
                for key in (
                    "estimated_departure",
                    "delay_seconds",
                    "realtime_updated_at",
                    "cancelled",
                    "vehicle_id",
                    "has_vehicle_position",
                ):
                    row.pop(key, None)
        return result

    @router.get("/trips/{trip_id}")
    async def trip(
        trip_id: str,
        service_date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
        include_realtime: bool = Query(True, alias="realtime"),
    ):
        ready()
        try:
            day = datetime.strptime(service_date, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(422, "Neplatné datum") from None
        result = await asyncio.to_thread(timetable.trip, trip_id, day)
        use_realtime = settings.realtime_enabled and include_realtime
        result["realtime_enabled"] = use_realtime
        if use_realtime:
            if result["active"] and realtime.in_trip_window(result["stops"], day, time.time()):
                await demand.request(wait=not realtime.fresh(realtime.snapshot.timestamp, time.time()))
            result["vehicles"] = (
                realtime.frozen().trip_vehicles(trip_id, result["stops"], day, time.time())
                if result["active"] else []
            )
        return result

    @router.get("/map/routes")
    def map_routes():
        ready()
        return catalogue(timetable)

    @router.post("/map/stops")
    def selected_stops(selections: list[MapSelection]):
        ready()
        if len(selections) > 20:
            raise HTTPException(422, "Vyberte nejvýše 20 linek.")
        return map_stops(timetable, selections)

    @router.post("/map/vehicles")
    async def selected_vehicles(
        selections: list[MapSelection], include_realtime: bool = Query(True, alias="realtime"),
    ):
        ready()
        if len(selections) > 20:
            raise HTTPException(422, "Vyberte nejvýše 20 linek.")
        use_realtime = settings.realtime_enabled and include_realtime
        valid_selection = (
            await asyncio.to_thread(timetable.has_map_selection, selections)
            if use_realtime and selections else False
        )
        if use_realtime and valid_selection:
            await demand.request(wait=not realtime.fresh(realtime.snapshot.timestamp, time.time()))
        return await asyncio.to_thread(
            map_vehicles, timetable, realtime.frozen() if use_realtime else schedule_only,
            selections, use_realtime
        )

    @router.get("/vehicles")
    async def vehicles(
        trip_id: str | None = None, include_realtime: bool = Query(True, alias="realtime"),
    ):
        ready()
        if not (settings.realtime_enabled and include_realtime):
            return {"realtime_enabled": False, "vehicles": []}
        if trip_id and not await asyncio.to_thread(timetable.has_trip, trip_id):
            return {"vehicles": []}
        await demand.request(wait=not realtime.fresh(realtime.snapshot.timestamp, time.time()))

        view = realtime.frozen()

        def result():
            ids = {key[0] for key in view.snapshot.vehicles if not trip_id or key[0] == trip_id}
            with timetable.connect() as db:
                positions = {key: timetable.trip_stops(db, key) for key in ids}
            return {"vehicles": view.vehicle_list(trip_id, stops_by_trip=positions)}

        return await asyncio.to_thread(result)

    return router, runtime, lifespan, readiness


def create_app(settings=None):
    settings = settings or Settings()
    sources = {"idsjmk": (
        "IDS JMK", settings, TZ,
        {"name": "KORDIS JMK", "url": "https://www.idsjmk.cz/a/kontakty.html", "license": "CC BY 4.0"},
    )}
    if settings.bratislava_enabled:
        sources["bratislava"] = (
            "Bratislava (MHD)",
            replace(
                settings,
                data_dir=settings.data_dir / "sources" / "bratislava",
                gtfs_url=BRATISLAVA_GTFS,
                realtime_enabled=False,
            ),
            ZoneInfo("Europe/Bratislava"),
            {
                "name": "Dopravný podnik Bratislava",
                "url": "https://data.bratislava.sk/datasets/aba12fd2cbac4843bc7406151bc66106/about",
                "license": "CC BY 4.0",
            },
        )

    runtimes = {}
    lifespans = {}

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as stack:
            for source_lifespan in lifespans.values():
                await stack.enter_async_context(source_lifespan(app))
            yield

    app = FastAPI(
        title="GTFS Hub CZ/SK",
        version=API_VERSION,
        lifespan=lifespan,
        description="Jízdní řády, odjezdy a dostupná data v reálném čase podle zdroje.",
    )

    @app.exception_handler(KeyError)
    async def not_found(request, exc):
        return JSONResponse(status_code=404, content={"detail": "Zastávka nebo spoj neexistuje"})

    @app.get("/health/live")
    def live():
        return {"status": "ok"}

    @app.get(SOURCE_PREFIX)
    def list_sources():
        return {"sources": [
            {
                "id": source_id,
                "name": name,
                "timezone": tz.key,
                "ready": runtimes[source_id].timetable.ready,
                "realtime_enabled": source_settings.realtime_enabled,
                "attribution": attribution,
            }
            for source_id, (name, source_settings, tz, attribution) in sources.items()
        ]}

    for source_id, (_, source_settings, tz, _) in sources.items():
        router, runtime, source_lifespan, readiness = source_routes(
            source_settings, tz, f"{SOURCE_PREFIX}/{source_id}"
        )
        runtimes[source_id] = runtime
        lifespans[source_id] = source_lifespan
        app.include_router(router, tags=[source_id])
        if source_id == "idsjmk":
            app.add_api_route("/health/ready", readiness, methods=["GET"])
            app.state = runtime

    app.state.sources = runtimes
    app.add_middleware(
        StatisticsMiddleware,
        statistics=app.state.statistics,
        sources={f"{SOURCE_PREFIX}/{key}/": runtime.statistics for key, runtime in runtimes.items()},
    )
    return app


app = create_app()

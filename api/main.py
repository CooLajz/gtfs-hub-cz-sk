import asyncio
import hashlib
import logging
import time
import uuid
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import date as Date
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from starlette.datastructures import State

from .config import SOURCE_DEFINITIONS, Settings
from .demand import RealtimeDemand
from .downloads import SourceDownloader, source_key
from .gtfs import Timetable, iso
from .models import DepartureBoard, MapSelection
from .realtime import Realtime
from .statistics import Statistics, StatisticsMiddleware
from .stop_identity import KINDS, StopIdentityError
from .vehicle_map import catalogue, map_stops, map_vehicles

LOG = logging.getLogger("gtfs_hub")


API_VERSION = "0.4.0"
API_PREFIX = "/api/v1"
SOURCE_PREFIX = f"{API_PREFIX}/sources"


def source_routes(settings, tz, prefix, data_dir, download_enabled, *, group_by_stop_code=False):
    timetable = Timetable(data_dir, tz, group_by_stop_code=group_by_stop_code)
    realtime = Realtime(settings.realtime_max_age)
    schedule_only = Realtime(settings.realtime_max_age)
    demand = RealtimeDemand(
        enabled=download_enabled and settings.realtime_enabled,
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
            return timetable.download_identity()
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
            try:
                await asyncio.to_thread(timetable.prune_history)
            except OSError as exc:
                LOG.warning("Úklid uložených jízdních řádů selhal: %s", type(exc).__name__)
            delay = downloader.remaining("gtfs", settings.gtfs_url, timetable.download_identity())
            if delay > 0:
                await asyncio.sleep(delay)
            try:
                await downloader.update(
                    client,
                    "gtfs",
                    settings.gtfs_url,
                    timetable.directory / "gtfs-download.tmp",
                    100 * 1024 * 1024,
                    timetable.download_identity,
                    accept_static,
                    interval=settings.gtfs_interval,
                )
                state.update(gtfs_last_checked=iso(time.time(), tz), gtfs_error=None)
            except Exception as exc:
                state["gtfs_error"] = type(exc).__name__
                LOG.warning("Import GTFS selhal: %s", type(exc).__name__)
            # The persistent source deadline also survives application restarts.
            await asyncio.sleep(max(1, downloader.remaining(
                "gtfs", settings.gtfs_url, timetable.download_identity()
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
                if download_enabled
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

    def source_status():
        sources = statistics.public_sources()
        for name, enabled, interval in (
            ("gtfs", download_enabled, settings.gtfs_interval),
            ("realtime", download_enabled and settings.realtime_enabled, settings.realtime_interval),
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
        result["stop_identities"] = timetable.metadata().get("stop_identities")
        return result

    @router.get("/status")
    def status():
        today = datetime.now(tz).date()
        meta, identities = timetable.schedule_status(today)
        valid_to = meta.get("valid_to")
        return {
            "version": API_VERSION,
            "instance_id": instance_id,
            "ready": bool(meta),
            **state,
            "schedule": meta,
            "stop_identities": identities,
            "downloads": source_status(),
            "schedule_expired": bool(valid_to and valid_to < today.strftime("%Y%m%d")),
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

    @router.get("/stop-identities")
    def stop_identities(
        revision: int | None = Query(None, ge=1),
        kind: str | None = None,
        stop_key: str | None = Query(None, min_length=1, max_length=100),
        stop_id: str | None = Query(None, min_length=1),
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=500),
    ):
        ready()
        if kind is not None and kind not in KINDS[1:]:
            raise HTTPException(422, "Neznámý druh změny zastávky.")
        return timetable.identity_changes(revision, kind, stop_key, stop_id, offset, limit)

    @router.get("/stop-identities/resolve")
    def resolve_stop(stop_id: str = Query(min_length=1), name: str | None = None):
        ready()
        stop = timetable.resolve_stop(stop_id, datetime.now(tz), name)
        return {"instance_id": instance_id, **stop}

    @router.get("/stops")
    def stops(query: str = Query("", max_length=100), limit: int = Query(20, ge=1, le=100)):
        ready()
        return {"stops": timetable.search(query.strip(), limit, datetime.now(tz).date())}

    @router.get("/stops/{stop_id}")
    def stop_detail(stop_id: str):
        ready()
        return {"instance_id": instance_id, **timetable.detail(stop_id, datetime.now(tz))}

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
            resolved = await asyncio.to_thread(timetable.resolve_stop, stop_id, datetime.now(tz))
            stop_id = resolved["stop_key"]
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
            include_alerts=use_realtime,
        )
        result["realtime_enabled"] = use_realtime
        if use_realtime:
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
            today = datetime.now(tz).date()
            positions = {}
            with timetable.snapshots() as snapshots:
                for key in view.snapshot.vehicles:
                    vehicle_trip, start_date = key
                    if trip_id and vehicle_trip != trip_id:
                        continue
                    try:
                        day = Date.fromisoformat(start_date) if start_date else today
                    except ValueError:
                        continue
                    db = timetable.snapshot_for_day(snapshots, day).db
                    positions[key] = timetable.trip_stops(db, vehicle_trip)
            return {"vehicles": view.vehicle_list(trip_id, stops_by_vehicle=positions)}

        return await asyncio.to_thread(result)

    return router, runtime, lifespan


def create_app(settings=None):
    settings = settings or Settings()
    sources = {
        source_id: config for source_id, config in settings.sources.items() if config.enabled
    }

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

    @app.exception_handler(StopIdentityError)
    async def stop_identity_error(request, exc):
        return JSONResponse(status_code=exc.status, content={
            "detail": str(exc), "code": exc.code, "candidates": exc.candidates,
        })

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
                "name": SOURCE_DEFINITIONS[source_id].name,
                "timezone": SOURCE_DEFINITIONS[source_id].timezone,
                "ready": runtimes[source_id].timetable.ready,
                "realtime_enabled": config.realtime_enabled,
                "attribution": {
                    "name": SOURCE_DEFINITIONS[source_id].attribution_name,
                    "url": SOURCE_DEFINITIONS[source_id].attribution_url,
                    "license": SOURCE_DEFINITIONS[source_id].attribution_license,
                },
            }
            for source_id, config in sources.items()
        ]}

    @app.get("/health/ready")
    def readiness():
        if not any(runtime.timetable.ready for runtime in runtimes.values()):
            raise HTTPException(503, "Žádný zapnutý zdroj nemá připravené jízdní řády.")
        return {"status": "ready"}

    for source_id, config in sources.items():
        definition = SOURCE_DEFINITIONS[source_id]
        router, runtime, source_lifespan = source_routes(
            config, ZoneInfo(definition.timezone), f"{SOURCE_PREFIX}/{source_id}",
            settings.data_dir / (definition.data_path or f"sources/{source_id}"),
            settings.download_enabled,
            group_by_stop_code=definition.group_by_stop_code,
        )
        runtimes[source_id] = runtime
        lifespans[source_id] = source_lifespan
        app.include_router(router, tags=[source_id])

    if runtimes:
        app.state = next(iter(runtimes.values()))
    app.state.sources = runtimes
    app.add_middleware(
        StatisticsMiddleware,
        statistics=next((runtime.statistics for runtime in runtimes.values()), None),
        sources={f"{SOURCE_PREFIX}/{key}/": runtime.statistics for key, runtime in runtimes.items()},
    )
    return app


app = create_app()

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class SourceDefinition:
    name: str
    timezone: str
    gtfs_url: str
    attribution_name: str
    attribution_url: str
    enabled: bool = False
    realtime_url: str = ""
    data_path: str | None = None
    attribution_license: str = "CC BY 4.0"
    group_by_stop_code: bool = False


SOURCE_DEFINITIONS = {
    "idsjmk": SourceDefinition(
        name="IDS JMK", timezone="Europe/Prague",
        gtfs_url="https://kordis-jmk.cz/gtfs/gtfs.zip",
        realtime_url="https://kordis-jmk.cz/gtfs/gtfsReal.dat",
        attribution_name="KORDIS JMK", attribution_url="https://www.idsjmk.cz/a/kontakty.html",
        enabled=True, data_path=".",
    ),
    "bratislava": SourceDefinition(
        name="Bratislava (MHD)", timezone="Europe/Bratislava",
        gtfs_url="https://www.arcgis.com/sharing/rest/content/items/aba12fd2cbac4843bc7406151bc66106/data",
        attribution_name="Dopravný podnik Bratislava",
        attribution_url="https://data.bratislava.sk/datasets/aba12fd2cbac4843bc7406151bc66106/about",
        group_by_stop_code=True,
    ),
    "olomouc": SourceDefinition(
        name="Olomouc (MHD)", timezone="Europe/Prague",
        gtfs_url="https://www.dpmo.cz/doc/dpmo-olomouc-cz.zip",
        attribution_name="Dopravní podnik města Olomouce, a.s.",
        attribution_url="https://www.dpmo.cz/informace-pro-cestujici/jizdni-rady/",
        attribution_license="Podmínky DPMO",
        group_by_stop_code=True,
    ),
    "presov": SourceDefinition(
        name="Prešov (MHD)", timezone="Europe/Bratislava",
        gtfs_url="https://www.arcgis.com/sharing/rest/content/items/f1033ca6c2f4461d9aba285e1c7cb079/data",
        attribution_name="Dopravný podnik mesta Prešov, akciová spoločnosť",
        attribution_url="https://www.arcgis.com/home/item.html?id=f1033ca6c2f4461d9aba285e1c7cb079",
    ),
}


@dataclass(frozen=True)
class SourceSettings:
    enabled: bool
    gtfs_url: str
    gtfs_interval: int = 86400
    realtime_enabled: bool = False
    realtime_url: str = ""
    realtime_interval: int = 60
    realtime_idle_timeout: int = 300
    realtime_max_age: int = 180


def source_settings():
    result = {}
    for source_id, definition in SOURCE_DEFINITIONS.items():
        prefix = source_id.upper()
        values = {
            "enabled": os.getenv(f"{prefix}_ENABLED", str(definition.enabled)).strip().lower() == "true",
            "gtfs_url": os.getenv(f"{prefix}_GTFS_URL", definition.gtfs_url),
            "gtfs_interval": max(3600, int(os.getenv(f"{prefix}_GTFS_INTERVAL_SECONDS", "86400"))),
        }
        if definition.realtime_url:
            values.update(
                realtime_enabled=os.getenv(f"{prefix}_REALTIME_ENABLED", "false").strip().lower() == "true",
                realtime_url=os.getenv(f"{prefix}_REALTIME_URL", definition.realtime_url),
                realtime_interval=max(15, int(os.getenv(f"{prefix}_REALTIME_INTERVAL_SECONDS", "60"))),
                realtime_idle_timeout=max(
                    0, int(os.getenv(f"{prefix}_REALTIME_IDLE_TIMEOUT_SECONDS", "300"))
                ),
                realtime_max_age=max(30, int(os.getenv(f"{prefix}_REALTIME_MAX_AGE_SECONDS", "180"))),
            )
        result[source_id] = SourceSettings(**values)
    return result


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("DATA_DIR", "data")))
    download_enabled: bool = field(
        default_factory=lambda: os.getenv("DOWNLOAD_ENABLED", "true").strip().lower() == "true"
    )
    sources: dict[str, SourceSettings] = field(default_factory=source_settings)

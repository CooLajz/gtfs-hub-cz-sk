import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("DATA_DIR", "data")))
    gtfs_url: str = field(default_factory=lambda: os.getenv("GTFS_URL", "https://kordis-jmk.cz/gtfs/gtfs.zip"))
    realtime_enabled: bool = field(
        default_factory=lambda: os.getenv("REALTIME_ENABLED", "false").strip().lower() == "true"
    )
    realtime_url: str = field(
        default_factory=lambda: os.getenv("REALTIME_URL", "https://kordis-jmk.cz/gtfs/gtfsReal.dat")
    )
    gtfs_interval: int = field(
        default_factory=lambda: max(3600, int(os.getenv("GTFS_INTERVAL_SECONDS", "86400")))
    )
    realtime_interval: int = field(
        default_factory=lambda: max(15, int(os.getenv("REALTIME_INTERVAL_SECONDS", "60")))
    )
    realtime_idle_timeout: int = field(
        default_factory=lambda: max(0, int(os.getenv("REALTIME_IDLE_TIMEOUT_SECONDS", "300")))
    )
    realtime_max_age: int = field(
        default_factory=lambda: max(30, int(os.getenv("REALTIME_MAX_AGE_SECONDS", "180")))
    )
    download_enabled: bool = field(
        default_factory=lambda: os.getenv("DOWNLOAD_ENABLED", "true").strip().lower() == "true"
    )
    bratislava_enabled: bool = field(
        default_factory=lambda: os.getenv("BRATISLAVA_ENABLED", "false").strip().lower() == "true"
    )

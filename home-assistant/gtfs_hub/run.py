"""Translate Supervisor options and replace the launcher with an unprivileged API."""

import json
import os
import socket
import sys
from pathlib import Path

PARSER_UID = 10001
PARSER_GID = 10001

BOOLEANS = {
    "idsjmk_enabled": True,
    "idsjmk_realtime_enabled": False,
    "bratislava_enabled": False,
    "olomouc_enabled": False,
    "presov_enabled": False,
}
INTERVALS = {
    "idsjmk_gtfs_interval_seconds": (86400, 3600),
    "idsjmk_realtime_interval_seconds": (60, 15),
    "idsjmk_realtime_idle_timeout_seconds": (300, 0),
    "idsjmk_realtime_max_age_seconds": (180, 30),
    "bratislava_gtfs_interval_seconds": (86400, 3600),
    "olomouc_gtfs_interval_seconds": (86400, 3600),
    "presov_gtfs_interval_seconds": (86400, 3600),
}


def options_environment(options):
    if not isinstance(options, dict):
        raise ValueError("Nastavení aplikace musí být objekt JSON.")
    unknown = options.keys() - BOOLEANS.keys() - INTERVALS.keys()
    if unknown:
        raise ValueError(
            "Nepodporované volby: "
            + ", ".join(sorted(unknown))
            + ". Použijte nastavení s předponou idsjmk_, bratislava_, olomouc_ nebo presov_."
        )
    environment = {}
    for key, default in BOOLEANS.items():
        value = options.get(key, default)
        if type(value) is not bool:
            raise ValueError(f"Volba {key} musí být přepínač.")
        environment[key.upper()] = str(value).lower()
    for key, (default, minimum) in INTERVALS.items():
        value = options.get(key, default)
        if type(value) is not int or value < minimum:
            raise ValueError(f"Volba {key} musí být celé číslo nejméně {minimum}.")
        environment[key.upper()] = str(value)
    return environment


def prepare_data_directory(data):
    data.mkdir(exist_ok=True)
    if data.is_symlink():
        raise ValueError("Datový adresář parseru nesmí být symbolický odkaz.")
    # Supervisor restore copies the files without preserving their owners.
    for _, _, files, directory_fd in os.fwalk(data, follow_symlinks=False):
        os.fchown(directory_fd, PARSER_UID, PARSER_GID)
        for file in files:
            os.chown(file, PARSER_UID, PARSER_GID, dir_fd=directory_fd, follow_symlinks=False)


def main():
    # Fail closed if Supervisor's configuration is missing or malformed.
    options = json.loads(Path("/data/options.json").read_text())
    os.environ.update(options_environment(options))
    data = Path("/data/parser")
    prepare_data_directory(data)
    os.environ["DATA_DIR"] = str(data)
    os.setgroups([])
    os.setgid(PARSER_GID)
    os.setuid(PARSER_UID)
    hostname = socket.gethostname().replace("_", "-")
    print(f"Adresa API pro integraci na tomto HA: http://{hostname}:8080", flush=True)
    print("Při prvním spuštění vyčkejte na dokončení importu jízdních řádů.", flush=True)
    os.execv(
        sys.executable,
        [
            sys.executable,
            "-m",
            "uvicorn",
            "api.main:app",
            "--host",
            "0.0.0.0",
            "--port",
            "8080",
            "--workers",
            "1",
            "--no-access-log",
        ],
    )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Aplikaci nelze spustit. Zkontrolujte nastavení a datový adresář: {exc}") from exc

"""Check Supervisor option handling without importing or starting the API."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "home-assistant/gtfs_hub"
spec = importlib.util.spec_from_file_location("ha_run", APP / "run.py")
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


def test_supervisor_defaults_match_api(monkeypatch):
    from api.config import Settings

    manifest = json.loads((APP / "manifest.json").read_text())
    environment = launcher.options_environment(manifest["options"])
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    settings = Settings()
    jmk, bratislava = settings.sources["idsjmk"], settings.sources["bratislava"]
    olomouc = settings.sources["olomouc"]
    presov = settings.sources["presov"]
    assert jmk.enabled and not jmk.realtime_enabled
    assert not bratislava.enabled and not olomouc.enabled and not presov.enabled
    assert {source.gtfs_interval for source in settings.sources.values()} == {86400}
    assert (jmk.realtime_interval, jmk.realtime_max_age, jmk.realtime_idle_timeout) == (60, 180, 300)
    assert launcher.options_environment({}) == environment
    assert manifest["options"].keys() == manifest["schema"].keys()
    labels = json.loads((APP / "translations/cs.json").read_text())["configuration"]
    assert labels.keys() == manifest["schema"].keys()


def test_custom_options(monkeypatch):
    from api.config import Settings

    environment = launcher.options_environment({
        "idsjmk_enabled": False, "idsjmk_realtime_enabled": True,
        "idsjmk_gtfs_interval_seconds": 3600,
        "idsjmk_realtime_interval_seconds": 15, "idsjmk_realtime_max_age_seconds": 30,
        "bratislava_enabled": True, "bratislava_gtfs_interval_seconds": 7200,
        "olomouc_enabled": True, "olomouc_gtfs_interval_seconds": 10800,
        "presov_enabled": True, "presov_gtfs_interval_seconds": 14400,
    })
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    settings = Settings()
    jmk, bratislava = settings.sources["idsjmk"], settings.sources["bratislava"]
    assert not jmk.enabled and bratislava.enabled
    assert jmk.realtime_enabled and not bratislava.realtime_enabled
    assert jmk.gtfs_interval == 3600 and bratislava.gtfs_interval == 7200
    olomouc = settings.sources["olomouc"]
    assert olomouc.enabled and not olomouc.realtime_enabled and olomouc.gtfs_interval == 10800
    presov = settings.sources["presov"]
    assert presov.enabled and not presov.realtime_enabled and presov.gtfs_interval == 14400
    assert (jmk.realtime_interval, jmk.realtime_max_age) == (15, 30)


@pytest.mark.parametrize("options", [
    {"idsjmk_realtime_idle_timeout_seconds": -1}, {"idsjmk_realtime_idle_timeout_seconds": True},
    [], None, {"idsjmk_realtime_enabled": "false"}, {"idsjmk_enabled": 1},
    {"idsjmk_gtfs_interval_seconds": 3599}, {"bratislava_gtfs_interval_seconds": 3599},
    {"olomouc_gtfs_interval_seconds": 3599}, {"presov_gtfs_interval_seconds": 3599},
    {"idsjmk_realtime_interval_seconds": 14}, {"idsjmk_realtime_max_age_seconds": 29},
    {"idsjmk_gtfs_interval_seconds": True}, {"bratislava_enabled": "true"},
    {"idsjmk_realtime_interval_seconds": "60"}, {"idsjmk_realtime_max_age_seconds": 60.5},
    {"realtime_enabled": True}, {"gtfs_interval_seconds": 86400},
])
def test_invalid_options_fail_before_start(options):
    with pytest.raises(ValueError):
        launcher.options_environment(options)


def test_settings_read_environment_when_constructed(monkeypatch, tmp_path):
    from api.config import Settings

    before = Settings()
    monkeypatch.setenv("IDSJMK_ENABLED", "false")
    monkeypatch.setenv("IDSJMK_REALTIME_ENABLED", "true")
    monkeypatch.setenv("BRATISLAVA_ENABLED", "true")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BRATISLAVA_GTFS_INTERVAL_SECONDS", "7200")
    after = Settings()
    assert not after.sources["idsjmk"].enabled
    assert after.sources["idsjmk"].realtime_enabled and after.sources["bratislava"].enabled
    assert after.data_dir == tmp_path
    assert after.sources["bratislava"].gtfs_interval == 7200
    assert before.data_dir != after.data_dir

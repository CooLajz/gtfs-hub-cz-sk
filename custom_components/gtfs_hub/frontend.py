"""Serve the bundled dashboard card through Home Assistant."""

import hashlib
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig

CARD_PATH = Path(__file__).parent / "www" / "gtfs-hub-departures-card.js"
CARD_URL = "/gtfs_hub/gtfs-hub-departures-card.js"


async def async_register_card(hass):
    """Register once during integration setup, independently of board entries."""
    helper = CARD_PATH.with_name("board-visibility.js")
    helper_content = await hass.async_add_executor_job(helper.read_bytes)
    localization = CARD_PATH.with_name("localize.js")
    helper_content += await hass.async_add_executor_job(localization.read_bytes)
    for name in ("gtfs-hub-departures-card.js", "gtfs-hub-alerts-card.js", "gtfs-hub-map-card.js"):
        path = CARD_PATH.with_name(name)
        url = f"/gtfs_hub/{name}"
        content = await hass.async_add_executor_job(path.read_bytes)
        version = hashlib.sha256(content + helper_content).hexdigest()[:12]
        await hass.http.async_register_static_paths([StaticPathConfig(url, str(path), False)])
        add_extra_js_url(hass, f"{url}?v={version}")

    vendor = CARD_PATH.parent / "map-vendor"
    await hass.http.async_register_static_paths([
        StaticPathConfig("/gtfs_hub/map-vendor", str(vendor), False)
    ])

    await hass.http.async_register_static_paths([
        StaticPathConfig("/gtfs_hub/board-visibility.js", str(helper), False),
        StaticPathConfig("/gtfs_hub/localize.js", str(localization), False),
    ])

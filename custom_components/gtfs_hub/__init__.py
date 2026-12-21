"""Home Assistant sources with departure-board subentries."""

import logging
from datetime import timedelta

from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .board_visibility import register_visibility
from .client import APIError, Client
from .const import DOMAIN, PLATFORMS
from .coordinator import BoardCoordinator
from .frontend import async_register_card
from .vehicle_map import register_map

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
_LOGGER = logging.getLogger(__name__)


async def async_setup(hass, config):
    await async_register_card(hass)
    register_map(hass)
    register_visibility(hass)
    return True


async def async_setup_entry(hass, entry):
    source_id = entry.data.get("source_id")
    if not isinstance(source_id, str) or not source_id:
        raise ConfigEntryError("Připojení nemá zvolenou oblast. Přidejte nové připojení v integraci.")
    client = Client(async_get_clientsession(hass), entry.data["base_url"], source_id)

    def coordinator(name, fetch, seconds):
        async def update():
            try:
                return await fetch()
            except APIError as exc:
                raise UpdateFailed("GTFS Hub CZ/SK API není dostupné") from exc
        return DataUpdateCoordinator(
            hass, _LOGGER, name=name, update_method=update,
            update_interval=timedelta(seconds=seconds), config_entry=entry,
        )

    statistics = coordinator(f"{entry.title} statistics", client.statistics, 60)
    # A missing statistics endpoint on an older server must not disable departures.
    await statistics.async_refresh()
    boards = {}
    for subentry in entry.subentries.values():
        if subentry.subentry_type != "board":
            continue

        board_coordinator = BoardCoordinator(hass, entry, subentry, client)
        if board_coordinator.continuous:
            await board_coordinator.async_refresh()
        elif not subentry.data.get("stop_key"):
            try:
                await board_coordinator.async_stop_reference()
            except APIError as exc:
                # Retry on next use without waking the board or requesting realtime data.
                _LOGGER.debug("Tabuli %s zatím nelze převést (%s)", subentry.title, exc)
        boards[subentry.subentry_id] = board_coordinator
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "statistics": statistics, "boards": boards, "client": client,
        "source_settings": dict(entry.data),
        "board_settings": {key: dict(board.subentry.data) for key, board in boards.items()},
    }
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_reload_entry(hass, entry):
    runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    settings = {key: dict(s.data) for key, s in entry.subentries.items() if s.subentry_type == "board"}

    def same_board(key, data):
        previous = runtime["board_settings"][key]
        ignored = {"continuous_updates"}
        if not previous.get("stop_key") and not runtime["boards"][key].selection_error:
            ignored.add("stop_key")
        return all(data.get(k) == previous.get(k) for k in (data.keys() | previous.keys()) - ignored)

    if (
        runtime and runtime["source_settings"] == dict(entry.data)
        and settings.keys() == runtime["board_settings"].keys()
        and all(same_board(key, data) for key, data in settings.items())
    ):
        for key, data in settings.items():
            if runtime["boards"][key].continuous != data.get("continuous_updates", False):
                runtime["boards"][key].set_continuous(data.get("continuous_updates", False))
        runtime["board_settings"] = settings
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass, entry):
    if await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        runtime = hass.data[DOMAIN].pop(entry.entry_id, None)
        if runtime:
            for coordinator in [runtime["statistics"], *runtime["boards"].values()]:
                await coordinator.async_shutdown()
        return True
    return False

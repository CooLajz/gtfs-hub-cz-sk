"""Source and board migration diagnostics without server addresses or stop names."""

from .client import APIError
from .const import DOMAIN


async def async_get_config_entry_diagnostics(hass, entry):
    runtime = hass.data[DOMAIN][entry.entry_id]
    result = {"source_id": entry.data["source_id"], "boards": []}
    try:
        status = await runtime["client"].get("status")
    except APIError:
        result["server_available"] = False
    else:
        result.update(
            server_available=True,
            same_source=status.get("instance_id") == entry.data["instance_id"],
            version=status.get("version"),
            latest_import=status.get("stop_identities"),
            active_schedule=(status.get("schedule") or {}).get("stop_identities"),
        )
    for board in runtime["boards"].values():
        result["boards"].append({
            "has_stop_key": bool(board.subentry.data.get("stop_key")),
            "selection_error": board.selection_error,
            "continuous": board.continuous,
            "last_update_success": board.last_update_success,
        })
    return result

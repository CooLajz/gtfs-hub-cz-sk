"""Server -> stop search -> stop/platform -> direction and line."""

import uuid
from collections import Counter
from urllib.parse import quote

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import APIError, Client, StopSelectionError, normalize_url
from .const import DOMAIN

# Required HA select fields reject empty strings even when an option is selected.
ALL_VALUES = "__all__"


def reference(stop):
    return stop.get("stop_key") or stop["id"]


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 2

    def __init__(self):
        self.settings = {}
        self.sources = {}
        self.stops = {}
        self.details = {}
        self.client = None

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input:
            try:
                base = normalize_url(user_input["base_url"])
                self.client = Client(async_get_clientsession(self.hass), base)
                sources = await self.client.list_sources()
                self.sources = {source["id"]: source["name"] for source in sources}
                if self.sources:
                    self.settings = {"base_url": base}
                    return await self.async_step_source()
                errors["base"] = "no_sources"
            except ValueError:
                errors["base"] = "invalid_url"
            except APIError:
                errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema({vol.Required("base_url"): str}), errors=errors,
        )

    async def async_step_source(self, user_input=None):
        errors = {}
        if user_input:
            try:
                source_id = user_input["source_id"]
                self.client = Client(async_get_clientsession(self.hass), self.settings["base_url"], source_id)
                status = await self.client.get("status")
                if not isinstance(status.get("instance_id"), str) or not status["instance_id"]:
                    errors["base"] = "cannot_connect"
                else:
                    self.settings.update(instance_id=status["instance_id"], source_id=source_id)
                    await self.async_set_unique_id(status["instance_id"])
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=f"{self.sources[source_id]} · {self.settings['base_url']}", data=self.settings,
                    )
            except APIError:
                errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="source",
            data_schema=vol.Schema({vol.Required("source_id"): vol.In(self.sources)}),
            errors=errors,
        )

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry):
        return {"board": BoardSubentryFlow}

    async def async_step_reconfigure(self, user_input=None):
        entry = self._get_reconfigure_entry()
        source_id = entry.data.get("source_id")
        if not isinstance(source_id, str) or not source_id:
            return self.async_abort(reason="missing_source")
        errors = {}
        if user_input:
            try:
                base = normalize_url(user_input["base_url"])
                client = Client(
                    async_get_clientsession(self.hass), base, source_id
                )
                status = await client.get("status")
                if status.get("instance_id") != entry.data["instance_id"]:
                    errors["base"] = "wrong_source"
                else:
                    return self.async_update_and_abort(entry, data_updates={"base_url": base})
            except ValueError:
                errors["base"] = "invalid_url"
            except APIError:
                errors["base"] = "cannot_connect"
        return self.async_show_form(step_id="reconfigure", errors=errors, data_schema=vol.Schema({
            vol.Required("base_url", default=entry.data["base_url"]): str,
        }))


class BoardSubentryFlow(config_entries.ConfigSubentryFlow):
    def __init__(self):
        self.settings = {}
        self.stops = {}
        self.details = {}
        self.client = None
        self.editing = None
        self.defaults = {}

    async def async_step_user(self, user_input=None):
        self.settings = dict(self._get_entry().data)
        self.client = Client(
            async_get_clientsession(self.hass),
            self.settings["base_url"],
            self.settings.get("source_id"),
        )
        return await self.async_step_search(user_input)

    async def async_step_search(self, user_input=None):
        errors = {}
        if user_input:
            try:
                result = await self.client.get("stops", {"query": user_input["query"], "limit": 50})
                stops = result.get("stops", [])
                self.stops = {
                    reference(stop): (
                        f"{stop['name']} · {stop['platform']}"
                        if stop.get("platform") else stop["name"]
                    )
                    for stop in stops
                }
                label_counts = Counter(self.stops.values())
                for stop in stops:
                    ref = reference(stop)
                    if label_counts[self.stops[ref]] > 1:
                        self.stops[ref] += f" · {stop['id']}"
                if self.stops:
                    return await self.async_step_stop()
                errors["base"] = "no_stops"
            except APIError:
                errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="search", data_schema=vol.Schema({
                vol.Required("query", default=self.defaults.get("stop_name", "").split(" · ")[0]): str,
            }), errors=errors
        )

    async def async_step_stop(self, user_input=None):
        errors = {}
        if user_input:
            try:
                stop_id = user_input["stop_id"]
                self.details = await self.client.get(f"stops/{quote(stop_id, safe='')}")
                if ("instance_id" in self.details
                        and self.details["instance_id"] != self.settings.get("instance_id")):
                    return self.async_abort(reason="wrong_source")
                name = self.details["name"]
                if self.details.get("platform"):
                    name += f" · {self.details['platform']}"
                name = self.stops.get(stop_id, name)
                self.settings.update(stop_id=self.details.get("id", stop_id), stop_name=name)
                return await self.async_step_board()
            except StopSelectionError:
                errors["base"] = "stop_selection"
            except APIError:
                errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="stop",
            data_schema=vol.Schema({vol.Required("stop_id"): vol.In(self.stops)}),
            errors=errors,
        )

    async def async_step_board(self, user_input=None):
        errors = {}
        choices = {reference(p): p for p in self.details.get("platforms", [])}
        if user_input:
            options = {k: user_input[k] for k in ("line", "direction", "limit")}
            options["realtime"] = user_input.get("realtime", True)
            for name in ("line", "direction"):
                if options[name] == ALL_VALUES:
                    options[name] = ""
            platform = user_input["platform"]
            selected = self.details if platform in ("", ALL_VALUES) else choices[platform]
            stop_id = selected.get("id", self.settings["stop_id"])
            key = selected.get("stop_key")
            data = {"stop_name": self.settings["stop_name"], "stop_id": stop_id, **options}
            if key:
                data["stop_key"] = key
            elif self.defaults.get("stop_key"):
                return self.async_abort(reason="upgrade_server")
            try:
                validation = {**options, "realtime": False}
                if key:
                    validation["stop_key"] = key
                await self.client.departures(key or stop_id, validation)
            except StopSelectionError:
                errors["base"] = "stop_selection"
            except APIError:
                errors["base"] = "cannot_connect"
            else:
                entry = self._get_entry()
                for board in entry.subentries.values():
                    if board is self.editing or board.subentry_type != "board":
                        continue
                    saved = board.data
                    if any(saved.get(f, "") != data[f] for f in ("line", "direction")):
                        continue
                    saved_key = saved.get("stop_key")
                    if key and not saved_key:
                        try:
                            saved_key = await self.client.resolve_board(saved, self.settings["instance_id"])
                        except StopSelectionError:
                            # A different unresolved board must not block explicit selection.
                            continue
                        except APIError:
                            return self.async_abort(reason="cannot_connect")
                    if (saved_key or saved["stop_id"]) == (key or stop_id):
                        return self.async_abort(reason="already_configured")
                title = self.settings["stop_name"]
                if options["line"]:
                    title += f" · {options['line']}"
                if self.editing:
                    return self.async_update_and_abort(entry, self.editing, title=title, data_updates=data)
                # Board identity is independent from the selection (which can change later).
                return self.async_create_entry(
                    title=title, unique_id=uuid.uuid4().hex, data=data,
                )
        platforms = {
            ALL_VALUES: "Všechna stanoviště",
            **{ref: p["platform"] or p.get("label") or p["id"] for ref, p in choices.items()},
        }
        saved = self.defaults
        previous = saved.get("stop_key") or saved.get("stop_id")
        platform = previous if previous in choices else ALL_VALUES
        line = saved.get("line") if saved.get("line") in self.details["lines"] else ALL_VALUES
        direction = (saved.get("direction") if saved.get("direction") in self.details["directions"]
                     else ALL_VALUES)
        return self.async_show_form(
            step_id="board",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required("platform", default=platform): vol.In(platforms),
                    vol.Required("line", default=line): vol.In(
                        {ALL_VALUES: "Všechny linky", **{v: v for v in self.details["lines"]}}
                    ),
                    vol.Required("direction", default=direction): vol.In(
                        {ALL_VALUES: "Všechny směry", **{v: v for v in self.details["directions"]}}
                    ),
                    vol.Required("realtime", default=saved.get("realtime", True)): bool,
                    vol.Required("limit", default=saved.get("limit", 10)):
                        vol.All(vol.Coerce(int), vol.Range(min=1, max=50)),
                }
            ),
        )

    async def async_step_reconfigure(self, user_input=None):
        subentry = self._get_reconfigure_subentry()
        if user_input:
            updates = {k: v for k, v in user_input.items() if k != "change_stop"}
            if user_input.get("change_stop"):
                self.editing = subentry
                self.defaults = {**subentry.data, **updates}
                return await self.async_step_user()
            return self.async_update_and_abort(
                self._get_entry(), subentry, data_updates=updates,
            )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema({
                vol.Optional("change_stop"): bool,
                vol.Required("realtime", default=subentry.data.get("realtime", True)): bool,
                vol.Required("limit", default=subentry.data.get("limit", 10)):
                    vol.All(vol.Coerce(int), vol.Range(min=1, max=50)),
            }),
        )

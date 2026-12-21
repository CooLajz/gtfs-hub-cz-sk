"""Small client shared by the config flow and coordinator."""

from urllib.parse import quote, urlsplit

import aiohttp


class APIError(Exception):
    """Invalid or unavailable GTFS Hub CZ/SK API."""


class StopSelectionError(APIError):
    """The hub could not identify the selected stop safely."""


class LegacyAPI(APIError):
    """A pre-0.4 server does not expose the resolver."""


def normalize_url(value):
    url = urlsplit(value.strip())
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ValueError("Invalid server URL")
    return value.strip().rstrip("/")


class Client:
    def __init__(self, session, base_url, source_id=None):
        self.session = session
        self.base_url = normalize_url(base_url)
        self.source_id = source_id

    async def list_sources(self):
        result = await self._request("/api/v1/sources")
        sources = result.get("sources")
        if not isinstance(sources, list) or any(
            not isinstance(source, dict)
            or not isinstance(source.get("id"), str)
            or not source["id"]
            or not isinstance(source.get("name"), str)
            for source in sources
        ):
            raise APIError("Invalid source catalogue")
        return sources

    async def get(self, path, params=None, *, payload=None):
        if not self.source_id:
            raise APIError("Zdroj jízdních řádů není nastavený.")
        source_path = quote(self.source_id, safe="")
        return await self._request(f"/api/v1/sources/{source_path}/{path}", params, payload=payload)

    async def _request(self, path, params=None, *, payload=None):
        try:
            async with self.session.request(
                "GET" if payload is None else "POST",
                f"{self.base_url}{path}",
                params=params,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as response:
                result = await response.json()
                if not isinstance(result, dict):
                    raise APIError("Invalid response")
                if response.status in (404, 409, 410) and result.get("code"):
                    raise StopSelectionError(result["code"])
                if (response.status == 404 and result.get("detail") == "Not Found"
                        and path.endswith("/stop-identities/resolve")):
                    raise LegacyAPI()
                if response.status != 200:
                    raise APIError(f"HTTP {response.status}")
                return result
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise APIError("API unavailable") from exc

    async def resolve_board(self, data, instance_id):
        params = {"stop_id": data["stop_id"]}
        if data.get("stop_name"):
            params["name"] = data["stop_name"]
        try:
            result = await self.get("stop-identities/resolve", params)
        except LegacyAPI:
            return None
        if not instance_id or result.get("instance_id") != instance_id:
            raise StopSelectionError("wrong_source")
        key = result.get("stop_key")
        if not isinstance(key, str) or not key:
            raise APIError("Invalid stop key")
        return key

    async def departures(self, stop_id, options):
        params = {
            "limit": options.get("limit", 10), "horizon": 1440,
            "realtime": str(options.get("realtime", True)).lower(),
        }
        for key in ("line", "direction"):
            if options.get(key):
                params[key] = options[key]
        result = await self.get(f"stops/{quote(stop_id, safe='')}/departures", params)
        if not isinstance(result.get("departures"), list) or "generated_at" not in result:
            raise APIError("Invalid departure response")
        if options.get("stop_key") and result.get("stop", {}).get("stop_key") != options["stop_key"]:
            raise StopSelectionError("ambiguous")
        return result

    async def statistics(self):
        result = await self.get("statistics/cumulative")
        metrics = ("requests", "downloads", "not_modified", "errors", "bytes",
                   "responses_2xx", "responses_3xx", "responses_4xx", "responses_5xx")
        lifetime = result.get("lifetime")
        if not isinstance(lifetime, dict):
            raise APIError("Invalid statistics response")
        for source in ("gtfs", "realtime", "api"):
            counters = lifetime.get(source)
            if not isinstance(counters, dict) or any(
                type(counters.get(key)) is not int or counters[key] < 0 for key in metrics
            ):
                raise APIError("Invalid statistics counters")
        return result

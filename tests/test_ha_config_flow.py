"""HA-specific regressions (run with Home Assistant installed)."""

import asyncio
from itertools import product
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

pytest.importorskip("homeassistant")
from custom_components.gtfs_hub.config_flow import ALL_VALUES, BoardSubentryFlow, ConfigFlow  # noqa: E402


@pytest.mark.parametrize("realtime", [False, True])
def test_all_filter_combinations(realtime):
    async def run():
        for platform, line, direction in product([ALL_VALUES, "U15118Z2"], [ALL_VALUES, "501"],
                                                 [ALL_VALUES, "Nebovidy, dolní konec"]):
            flow = BoardSubentryFlow()
            flow.context = {"source": "user"}
            flow.settings = {"stop_id": "U15118N1858", "stop_name": "Nebovidy, kostel",
                             "instance_id": "test", "base_url": "http://example.test"}
            flow.details = {"platforms": [{"id": "U15118Z2", "platform": "2"}],
                            "lines": ["501"], "directions": ["Nebovidy, dolní konec"]}
            flow.client = AsyncMock()
            form = await flow.async_step_board()
            schema = form["data_schema"]
            # HA frontend rejects empty required select values, even if labelled "all".
            defaults = schema({})
            assert all(defaults[name] for name in ("platform", "line", "direction"))
            for field, validator in schema.schema.items():
                if str(field) in ("platform", "line", "direction"):
                    assert "" not in validator.container
            data = schema({"platform": platform, "line": line, "direction": direction,
                           "limit": 10, "realtime": realtime})
            with patch.object(flow, "_get_entry", return_value=SimpleNamespace(subentries={})):
                result = await flow.async_step_board(data)
            assert result["type"] == "create_entry"
            stored = result["data"]
            assert stored["stop_id"] == ("U15118N1858" if platform == ALL_VALUES else platform)
            assert stored["realtime"] is realtime
            assert stored["line"] == ("" if line == ALL_VALUES else line)
            assert stored["direction"] == ("" if direction == ALL_VALUES else direction)
            flow.client.departures.assert_awaited_once_with(
                stored["stop_id"],
                {**{name: stored[name] for name in ("line", "direction", "limit")}, "realtime": False}
            )
            assert ALL_VALUES not in stored.values()
    asyncio.run(run())


def test_card_registration_uses_content_version():
    from hashlib import sha256
    from types import SimpleNamespace

    from custom_components.gtfs_hub.frontend import CARD_PATH, async_register_card

    async def run():
        hass = SimpleNamespace(
            async_add_executor_job=AsyncMock(side_effect=lambda function: function()),
            http=SimpleNamespace(async_register_static_paths=AsyncMock()),
        )
        with patch("custom_components.gtfs_hub.frontend.add_extra_js_url") as register:
            await async_register_card(hass)
        assert hass.http.async_register_static_paths.call_count == 5
        for call, name in zip(hass.http.async_register_static_paths.call_args_list[:3],
                              ("gtfs-hub-departures-card.js", "gtfs-hub-alerts-card.js",
                               "gtfs-hub-map-card.js"),
                              strict=True):
            path = CARD_PATH.with_name(name)
            url = f"/gtfs_hub/{name}"
            paths = call.args[0]
            assert len(paths) == 1
            assert paths[0].url_path == url
            assert paths[0].path == str(path)
            assert paths[0].cache_headers is False
            helper = CARD_PATH.with_name("board-visibility.js").read_bytes()
            helper += CARD_PATH.with_name("localize.js").read_bytes()
            version = sha256(path.read_bytes() + helper).hexdigest()[:12]
            register.assert_any_call(hass, f"{url}?v={version}")
        assert register.call_count == 3
        assets = [
            asset
            for call in hass.http.async_register_static_paths.call_args_list
            for asset in call.args[0]
        ]
        localization = next(asset for asset in assets if asset.url_path == "/gtfs_hub/localize.js")
        assert localization.path == str(CARD_PATH.with_name("localize.js"))
        assert localization.cache_headers is False

    asyncio.run(run())


def test_map_bridge_uses_entry_and_fixed_paths():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from custom_components.gtfs_hub.vehicle_map import request

    async def run():
        entry = SimpleNamespace(
            entry_id='source', domain='gtfs_hub',
            data={'source_id': 'bratislava', 'base_url': 'http://api.test'},
        )
        hass = SimpleNamespace(data={'gtfs_hub': {'source': object()}},
                               config_entries=SimpleNamespace(async_get_entry=Mock(return_value=entry)))
        connection = Mock()
        handler = request.__wrapped__
        msg = {'id': 1, 'entry_id': 'source', 'action': 'vehicles',
               'selections': [{'route_id': 'R', 'direction': '*'}]}
        with patch('custom_components.gtfs_hub.vehicle_map.async_get_clientsession'), \
             patch('custom_components.gtfs_hub.vehicle_map.Client') as client:
            client.return_value.get = AsyncMock(return_value={'vehicles': []})
            await handler(hass, connection, msg)
            assert client.call_args.args[2] == 'bratislava'
            client.return_value.get.assert_awaited_once_with('map/vehicles', payload=msg['selections'])
            connection.send_result.assert_called_once_with(1, {'vehicles': []})
            client.return_value.get.reset_mock()
            msg['action'] = 'stops'
            await handler(hass, connection, msg)
            client.return_value.get.assert_awaited_once_with('map/stops', payload=msg['selections'])
            client.return_value.get.reset_mock()
            entry.domain = 'other'
            await handler(hass, connection, msg)
            client.return_value.get.assert_not_awaited()
            connection.send_error.assert_called_once()

    asyncio.run(run())


def test_source_flow_creates_source_without_board_and_rejects_duplicate():
    async def run():
        flow = ConfigFlow()
        flow.context = {"source": "user"}
        flow.hass = Mock()
        with patch('custom_components.gtfs_hub.config_flow.async_get_clientsession'), \
             patch('custom_components.gtfs_hub.config_flow.Client') as client, \
             patch.object(flow, 'async_set_unique_id', new=AsyncMock()) as unique, \
             patch.object(flow, '_abort_if_unique_id_configured') as duplicate:
            client.return_value.get = AsyncMock(return_value={'ready': True, 'instance_id': 'server-a'})
            client.return_value.list_sources = AsyncMock(return_value=[{'id': 'idsjmk', 'name': 'IDS JMK'}])
            form = await flow.async_step_user({'base_url': 'http://example.test/'})
            assert form['step_id'] == 'source'
            result = await flow.async_step_source({'source_id': 'idsjmk'})
            assert result['data'] == {
                'base_url': 'http://example.test', 'instance_id': 'server-a', 'source_id': 'idsjmk',
            }
            unique.assert_awaited_once_with('server-a')
            duplicate.assert_called_once()
            client.return_value.get.assert_awaited_once_with('status')
        assert flow.async_get_supported_subentry_types(None) == {'board': BoardSubentryFlow}
    asyncio.run(run())


def test_board_uses_parent_url_and_duplicate_is_rejected():
    async def run():
        entry = SimpleNamespace(
            data={'source_id': 'idsjmk', 'base_url': 'http://source.test', 'instance_id': 'source'},
            subentries={},
        )
        flow = BoardSubentryFlow()
        flow.context = {'source': 'user'}
        flow.hass = Mock()
        with patch.object(flow, '_get_entry', return_value=entry), \
             patch('custom_components.gtfs_hub.config_flow.async_get_clientsession'), \
             patch('custom_components.gtfs_hub.config_flow.Client') as client:
            form = await flow.async_step_user()
            assert form['step_id'] == 'search'
            assert 'base_url' not in {str(key) for key in form['data_schema'].schema}
            assert client.call_args.args[1] == 'http://source.test'
            flow.settings.update(stop_id='stop', stop_name='Stop')
            flow.client.departures = AsyncMock()
            data = {'line': ALL_VALUES, 'direction': ALL_VALUES, 'platform': ALL_VALUES, 'limit': 10}
            first = await flow.async_step_board(data)
            entry.subentries['board'] = SimpleNamespace(
                unique_id=first['unique_id'], data=first['data'], subentry_type="board",
            )
            second = await flow.async_step_board(data)
            assert second['reason'] == 'already_configured'
    asyncio.run(run())


def test_statistics_entities_use_lifetime_and_remain_unavailable_on_failure():
    from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
    from homeassistant.const import UnitOfInformation

    from custom_components.gtfs_hub.sensor import StatisticsSensor

    coordinator = Mock(data={'lifetime': {'gtfs': {'bytes': 123}, 'realtime': {'bytes': 456}}},
                       last_update_success=True)
    entry = SimpleNamespace(data={'instance_id': 'server', 'base_url': 'http://source.test'}, title='Source')
    sensor = StatisticsSensor(coordinator, entry, 'total', 'bytes')
    assert sensor.native_value == 579
    assert sensor.state_class == SensorStateClass.TOTAL_INCREASING
    assert sensor.device_class == SensorDeviceClass.DATA_SIZE
    assert sensor.native_unit_of_measurement == UnitOfInformation.BYTES
    coordinator.last_update_success = False
    assert sensor.available is False
    # Failed polling never substitutes zero, which would manufacture a meter reset.
    assert sensor.native_value == 579
    coordinator.data = None
    assert sensor.native_value is None


def test_source_setup_isolates_failed_boards_and_statistics(tmp_path):
    from homeassistant.core import HomeAssistant

    from custom_components.gtfs_hub import async_setup_entry, async_unload_entry
    from custom_components.gtfs_hub.client import APIError
    from custom_components.gtfs_hub.sensor import async_setup_entry as setup_sensors

    async def run():
        hass = HomeAssistant(str(tmp_path))
        hass.config_entries = Mock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        boards = {
            key: SimpleNamespace(subentry_id=key, subentry_type='board', unique_id=key,
                                 title=key, data={'stop_id': key, 'continuous_updates': True})
            for key in ('good', 'bad')
        }
        entry = Mock(
            entry_id='source',
            data={'source_id': 'idsjmk', 'base_url': 'http://source.test', 'instance_id': 'source'},
            subentries=boards, title='Source', pref_disable_polling=False,
        )

        async def departures(stop, options):
            if stop == 'bad':
                raise APIError('Unavailable')
            return {'departures': [], 'generated_at': 'now'}

        with patch('custom_components.gtfs_hub.async_get_clientsession'), \
             patch('custom_components.gtfs_hub.Client') as client:
            client.return_value.statistics = AsyncMock(side_effect=APIError('Old API'))
            client.return_value.resolve_board = AsyncMock(return_value=None)
            client.return_value.departures = AsyncMock(side_effect=departures)
            assert await async_setup_entry(hass, entry)
            runtime = hass.data['gtfs_hub']['source']
            assert runtime['statistics'].last_update_success is False
            assert runtime['boards']['good'].last_update_success is True
            assert runtime['boards']['bad'].last_update_success is False
            client.return_value.statistics.assert_awaited_once()
            assert client.return_value.departures.await_count == 2
            assert runtime['statistics'].update_interval.total_seconds() == 60
            assert runtime['boards']['good'].update_interval.total_seconds() == 30
            add = Mock()
            await setup_sensors(hass, entry, add)
            assert len(add.call_args_list[0].args[0]) == 18
            assert add.call_args_list[1].kwargs == {'config_subentry_id': 'good'}
            assert add.call_args_list[2].kwargs == {'config_subentry_id': 'bad'}
            unavailable_board = add.call_args_list[2].args[0][0]
            assert unavailable_board.available is False
            assert unavailable_board.native_value is None
            assert unavailable_board.extra_state_attributes["refresh_mode"] == "continuous"
            assert unavailable_board.extra_state_attributes["departures"] == []
            client.return_value.statistics.side_effect = None
            client.return_value.statistics.return_value = {'lifetime': {}}
            await runtime['statistics'].async_refresh()
            assert runtime['statistics'].last_update_success is True
            assert await async_unload_entry(hass, entry)
            assert 'source' not in hass.data['gtfs_hub']
        await hass.async_stop()
    asyncio.run(run())


def test_subentry_reconfigure_updates_limit_without_changing_identity():
    async def run():
        flow = BoardSubentryFlow()
        flow.context = {'source': 'reconfigure'}
        entry = Mock()
        board = SimpleNamespace(data={'limit': 10})
        with patch.object(flow, '_get_entry', return_value=entry), \
             patch.object(flow, '_get_reconfigure_subentry', return_value=board), \
             patch.object(flow, 'async_update_and_abort', return_value={'type': 'abort'}) as update:
            form = await flow.async_step_reconfigure()
            assert form['data_schema']({}) == {'limit': 10, 'realtime': True}
            await flow.async_step_reconfigure({'limit': 25, 'realtime': False})
            update.assert_called_once_with(entry, board, data_updates={'limit': 25, 'realtime': False})
    asyncio.run(run())


def test_statistics_client_rejects_missing_negative_or_boolean_counters():
    from custom_components.gtfs_hub.client import APIError, Client

    async def run():
        client = Client(Mock(), 'http://source.test', 'idsjmk')
        metrics = ('requests', 'downloads', 'not_modified', 'errors', 'bytes',
                   'responses_2xx', 'responses_3xx', 'responses_4xx', 'responses_5xx')
        valid = {'lifetime': {source: dict.fromkeys(metrics, 0) for source in ('gtfs', 'realtime', 'api')}}
        with patch.object(client, 'get', new=AsyncMock(return_value=valid)):
            assert await client.statistics() == valid
            for bad in (-1, True, None, '100'):
                valid['lifetime']['gtfs']['bytes'] = bad
                with pytest.raises(APIError):
                    await client.statistics()
    asyncio.run(run())


def test_departures_client_sends_explicit_realtime_preference():
    from custom_components.gtfs_hub.client import Client

    async def run():
        client = Client(Mock(), 'http://source.test', 'idsjmk')
        with patch.object(client, 'get', new=AsyncMock(return_value={
            'departures': [], 'generated_at': 'now',
        })) as get:
            for options, expected in (({}, 'true'), ({'realtime': True}, 'true'),
                                      ({'realtime': False}, 'false')):
                await client.departures('P', options)
                assert get.call_args.args[1]['realtime'] == expected
    asyncio.run(run())


def test_map_trip_geometry_does_not_request_realtime():
    import inspect

    from custom_components.gtfs_hub.vehicle_map import request

    async def run():
        entry = SimpleNamespace(
            entry_id='source', domain='gtfs_hub',
            data={'source_id': 'idsjmk', 'base_url': 'http://source.test'},
        )
        hass = SimpleNamespace(config_entries=Mock(), data={'gtfs_hub': {'source': {}}})
        hass.config_entries.async_get_entry.return_value = entry
        connection = Mock()
        with patch('custom_components.gtfs_hub.vehicle_map.async_get_clientsession'), \
             patch('custom_components.gtfs_hub.vehicle_map.Client') as client:
            client.return_value.get = AsyncMock(return_value={'stops': []})
            await inspect.unwrap(request)(hass, connection, {
                'id': 1, 'entry_id': 'source', 'action': 'trip',
                'trip_id': 'T', 'service_date': '2026-10-13',
            })
            client.return_value.get.assert_awaited_once_with(
                'trips/T', {'service_date': '2026-10-13', 'realtime': 'false'},
            )
            connection.send_result.assert_called_once_with(1, {'stops': []})
    asyncio.run(run())


@pytest.mark.parametrize("source_id", ["idsjmk", "bratislava", "presov", "future_source"])
def test_source_selection_routes_status_and_boards(source_id):
    async def run():
        flow = ConfigFlow()
        flow.context = {"source": "user"}
        flow.hass = Mock()
        with patch('custom_components.gtfs_hub.config_flow.async_get_clientsession'), \
             patch('custom_components.gtfs_hub.config_flow.Client') as client, \
             patch.object(flow, 'async_set_unique_id', new=AsyncMock()), \
             patch.object(flow, '_abort_if_unique_id_configured'):
            client.return_value.get = AsyncMock(return_value={'instance_id': source_id})
            client.return_value.list_sources = AsyncMock(return_value=[{'id': source_id, 'name': source_id}])
            form = await flow.async_step_user({'base_url': 'http://example.test'})
            assert form['step_id'] == 'source'
            result = await flow.async_step_source({'source_id': source_id})
            assert client.call_args.args[2] == source_id
            assert result['data'].get('source_id', 'idsjmk') == source_id
            board_flow = BoardSubentryFlow()
            board_flow.hass = flow.hass
            with patch.object(board_flow, '_get_entry', return_value=SimpleNamespace(data=result['data'])):
                await board_flow.async_step_user()
            assert client.call_args.args[2] == source_id
    asyncio.run(run())


def test_platform_search_distinguishes_stops_with_identical_names():
    async def run():
        flow = BoardSubentryFlow()
        flow.context = {"source": "user"}
        flow.client = AsyncMock()
        flow.client.get.return_value = {'stops': [
            {'id': '1', 'name': 'Trnavské mýto', 'platform': 'A'},
            {'id': '2', 'name': 'Trnavské mýto', 'platform': 'B'},
            {'id': '3', 'name': 'Nádraží', 'platform': ''},
            {'id': '4', 'name': 'Hlavní nádraží', 'platform': ''},
            {'id': '5', 'name': 'Hlavní nádraží', 'platform': ''},
        ]}
        form = await flow.async_step_search({'query': 'nádraží'})
        assert form['step_id'] == 'stop'
        assert flow.stops == {
            '1': 'Trnavské mýto · A', '2': 'Trnavské mýto · B', '3': 'Nádraží',
            '4': 'Hlavní nádraží · 4', '5': 'Hlavní nádraží · 5',
        }
    asyncio.run(run())


@pytest.mark.parametrize("reference, name, platform", [
    ("2", "Trnavské mýto", "B"), ("sk_platform_2", "Železničná stanica", "2"),
])
def test_platform_is_kept_in_board_title(reference, name, platform):
    async def run():
        flow = BoardSubentryFlow()
        flow.context = {"source": "user"}
        flow.client = AsyncMock()
        flow.client.get.return_value = {
            'name': name, 'platform': platform, 'platforms': [], 'lines': ['14'], 'directions': [],
        }
        form = await flow.async_step_stop({'stop_id': reference})
        assert form['step_id'] == 'board'
        flow.client.get.assert_awaited_once_with(f'stops/{reference}')
        assert flow.settings['stop_name'] == f'{name} · {platform}'
    asyncio.run(run())


def test_source_flow_reports_no_enabled_sources():
    async def run():
        flow = ConfigFlow()
        flow.context = {"source": "user"}
        flow.hass = Mock()
        with patch('custom_components.gtfs_hub.config_flow.async_get_clientsession'), \
             patch('custom_components.gtfs_hub.config_flow.Client') as client:
            client.return_value.list_sources = AsyncMock(return_value=[])
            form = await flow.async_step_user({'base_url': 'http://example.test'})
        assert form['step_id'] == 'user'
        assert form['errors'] == {'base': 'no_sources'}
    asyncio.run(run())


def test_setup_rejects_internal_config_entry_without_source():
    from homeassistant.exceptions import ConfigEntryError

    from custom_components.gtfs_hub import async_setup_entry

    entry = SimpleNamespace(data={"base_url": "http://source.test", "instance_id": "source"})
    with pytest.raises(ConfigEntryError, match="nemá zvolenou oblast"):
        asyncio.run(async_setup_entry(Mock(), entry))


def test_legacy_board_migration_preserves_real_ha_registries_and_manual_reselection(tmp_path):
    from types import MappingProxyType

    from homeassistant import config_entries
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import issue_registry as ir

    from custom_components.gtfs_hub import async_setup_entry, async_unload_entry
    from custom_components.gtfs_hub.client import APIError, StopSelectionError
    from custom_components.gtfs_hub.diagnostics import async_get_config_entry_diagnostics
    from custom_components.gtfs_hub.sensor import DeparturesSensor
    from custom_components.gtfs_hub.switch import ContinuousUpdatesSwitch

    async def run():
        hass = HomeAssistant(str(tmp_path))
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        await ir.async_load(hass)
        await dr.async_load(hass)
        await er.async_load(hass)
        data = {"stop_name": "Nebovidy, u kostela", "stop_id": "U15118N1863", "line": "501",
                "direction": "Brno", "limit": 7, "realtime": False, "continuous_updates": False}
        entry = config_entries.ConfigEntry(
            version=2, minor_version=1, title="JMK", domain="gtfs_hub", source="user",
            data={"base_url": "http://source.test", "source_id": "idsjmk", "instance_id": "source"},
            unique_id="source", discovery_keys=MappingProxyType({}), options={},
            subentries_data=[{"title": "Tabule", "unique_id": "original", "subentry_type": "board",
                              "data": data}],
        )
        hass.config_entries._entries[entry.entry_id] = entry
        sub, = entry.subentries.values()
        sub_id = sub.subentry_id

        def register(identifiers, sensor_id, switch_id):
            device = dr.async_get(hass).async_get_or_create(
                config_entry_id=entry.entry_id, config_subentry_id=sub_id, identifiers=identifiers,
            )
            entities = [er.async_get(hass).async_get_or_create(
                domain, "gtfs_hub", uid, config_entry=entry, config_subentry_id=sub_id,
                device_id=device.id, suggested_object_id="moje_tabule",
            ) for domain, uid in (("sensor", sensor_id), ("switch", switch_id))]
            return [(e.entity_id, e.unique_id, e.device_id, e.config_subentry_id) for e in entities]

        previous = register({("gtfs_hub", "original")}, "original_departures", "original_continuous_updates")
        with patch("custom_components.gtfs_hub.async_get_clientsession"), \
             patch("custom_components.gtfs_hub.Client") as clients, \
             patch.object(hass.config_entries, "async_forward_entry_setups", new=AsyncMock()), \
             patch.object(hass.config_entries, "async_unload_platforms", new=AsyncMock(return_value=True)), \
             patch.object(hass.config_entries, "async_reload", new=AsyncMock()) as reload:
            client = clients.return_value
            client.statistics = AsyncMock(return_value={})
            client.get = AsyncMock(return_value={"instance_id": "source", "stop_identities": {"revision": 7}})
            client.resolve_board = AsyncMock(return_value="sk_group")
            client.departures = AsyncMock(return_value={
                "stop": {"stop_key": "sk_group", "id": "U15118N1866", "name": data["stop_name"]},
                "generated_at": "now", "departures": [],
            })
            assert await async_setup_entry(hass, entry)
            client.resolve_board.assert_awaited_once_with(data, "source")
            client.departures.assert_not_awaited()
            board = hass.data["gtfs_hub"][entry.entry_id]["boards"][sub_id]
            assert sub.data == {**data, "stop_key": "sk_group"}
            assert sub.unique_id == "original" and entry.subentries[sub_id] is sub
            sensor = DeparturesSensor(board, entry, sub)
            switch = ContinuousUpdatesSwitch(board, entry)
            assert register(sensor.device_info["identifiers"], sensor.unique_id, switch.unique_id) == previous
            assert len(er.async_get(hass).entities) == 2 and len(dr.async_get(hass).devices) == 1
            await board.async_manual_refresh()
            client.departures.assert_awaited_once_with("sk_group", sub.data)
            assert sensor.extra_state_attributes["stop_key"] == "sk_group"
            assert sensor.extra_state_attributes["stop_id"] == "U15118N1866"
            diagnostics = await async_get_config_entry_diagnostics(hass, entry)
            assert diagnostics["latest_import"]["revision"] == 7
            assert diagnostics["boards"][0]["has_stop_key"]
            assert "Nebovidy" not in str(diagnostics) and "source.test" not in str(diagnostics)
            client.departures.side_effect = StopSelectionError("merged")
            await board.async_manual_refresh()
            assert not sensor.available and client.departures.call_args.args[0] == "sk_group"
            issue = ir.async_get(hass).async_get_issue("gtfs_hub", "stop_selection_" + sub_id)
            assert issue.translation_placeholders["reason"] == "merged"
            client.departures.side_effect = APIError("temporarily unavailable")
            await board.async_manual_refresh()
            assert not sensor.available
            client.departures.side_effect = None
            await board.async_manual_refresh()
            assert ir.async_get(hass).async_get_issue("gtfs_hub", "stop_selection_" + sub_id) is None
            reload.assert_not_awaited()

            flow = BoardSubentryFlow()
            flow.hass = hass
            flow.context = {"source": "reconfigure"}
            with patch.object(flow, "_get_entry", return_value=entry), \
                 patch.object(flow, "_get_reconfigure_subentry", return_value=sub), \
                 patch("custom_components.gtfs_hub.config_flow.async_get_clientsession"), \
                 patch("custom_components.gtfs_hub.config_flow.Client") as search_client:
                c = search_client.return_value
                c.get = AsyncMock(side_effect=[
                    {"stops": [{"id": "new", "stop_key": "sk_new", "name": "Jinde"}]},
                    {"name": "Jinde", "id": "new", "stop_key": "sk_new",
                     "platforms": [{"id": "Z2", "stop_key": "sk_platform", "platform": "2"}],
                     "lines": ["501"], "directions": ["Brno"]},
                ])
                c.departures = AsyncMock()
                search = await flow.async_step_reconfigure({
                    "change_stop": True, "limit": 15, "realtime": False,
                })
                assert search["data_schema"]({}) == {"query": data["stop_name"]}
                await flow.async_step_search({"query": "Jinde"})
                assert list(flow.stops) == ["sk_new"]
                form = await flow.async_step_stop({"stop_id": "sk_new"})
                assert c.get.call_args.args[0] == "stops/sk_new"
                selected = form["data_schema"]({"platform": "sk_platform"})
                assert selected["line"] == "501" and selected["direction"] == "Brno"
                result = await flow.async_step_board(selected)
                assert result["reason"] == "reconfigure_successful"
                assert c.departures.call_args.args[0] == "sk_platform"
            await hass.async_block_till_done()
            reload.assert_awaited_once_with(entry.entry_id)
            assert sub.data == {**data, "stop_name": "Jinde", "stop_id": "Z2",
                                "stop_key": "sk_platform", "limit": 15}
            assert len(entry.subentries) == 1 and sub.subentry_id == sub_id and sub.unique_id == "original"
            sensor = DeparturesSensor(board, entry, sub)
            assert register(sensor.device_info["identifiers"], sensor.unique_id, switch.unique_id) == previous
            assert await async_unload_entry(hass, entry)
        await hass.async_stop()
    asyncio.run(run())


def test_stable_board_creation_and_duplicate_after_renumbering():
    async def run():
        flow = BoardSubentryFlow()
        flow.context = {"source": "user"}
        flow.settings = {"instance_id": "source"}
        flow.client = AsyncMock()
        form_data = {"line": "501", "direction": ALL_VALUES, "platform": ALL_VALUES, "limit": 7}
        entry = SimpleNamespace(subentries={})
        with patch.object(flow, "_get_entry", return_value=entry):
            flow.client.get.return_value = {"instance_id": "other"}
            result = await flow.async_step_stop({"stop_id": "sk_group"})
            assert result["reason"] == "wrong_source"
            flow.client.get.return_value = {
                "instance_id": "source", "id": "U15118N1866", "stop_key": "sk_group",
                "name": "Nebovidy", "platforms": [], "lines": ["501"], "directions": [],
            }
            await flow.async_step_stop({"stop_id": "sk_group"})
            created = await flow.async_step_board(form_data)
            assert created["data"]["stop_id"] == "U15118N1866"
            assert created["data"]["stop_key"] == "sk_group"
            assert flow.client.departures.call_args.args[0] == "sk_group"
            saved = {**created["data"], "stop_id": "U15118N1863"}
            entry.subentries["existing"] = SimpleNamespace(data=saved, subentry_type="board")
            assert (await flow.async_step_board(form_data))["reason"] == "already_configured"
            saved.pop("stop_key")
            flow.client.resolve_board.return_value = "sk_group"
            assert (await flow.async_step_board(form_data))["reason"] == "already_configured"
            flow.client.resolve_board.assert_awaited_once_with(saved, "source")
    asyncio.run(run())


def test_client_migrates_only_verified_references_and_recognizes_old_server():
    from custom_components.gtfs_hub.client import Client, StopSelectionError

    async def run():
        session = Mock()
        response = AsyncMock()
        session.request.return_value.__aenter__ = AsyncMock(return_value=response)
        session.request.return_value.__aexit__ = AsyncMock(return_value=False)
        client = Client(session, "http://example.test", "idsjmk")
        data = {"stop_id": "old", "stop_name": "Nebovidy"}
        response.status = 404
        response.json.return_value = {"detail": "Not Found"}
        assert await client.resolve_board(data, "source") is None
        for status, code in ((404, "unknown"), (409, "reused"), (410, "retired")):
            response.status = status
            response.json.return_value = {"code": code}
            with pytest.raises(StopSelectionError, match=code):
                await client.resolve_board(data, "source")
        response.status = 200
        response.json.return_value = {"instance_id": "source", "stop_key": "sk_verified"}
        with pytest.raises(StopSelectionError, match="wrong_source"):
            await client.resolve_board(data, "other")
        assert await client.resolve_board(data, "source") == "sk_verified"
        assert session.request.call_args.kwargs["params"] == {"stop_id": "old", "name": "Nebovidy"}
        response.json.return_value = {"departures": [], "generated_at": "now", "stop": {"stop_key": "other"}}
        with pytest.raises(StopSelectionError):
            await client.departures("sk_verified", {"stop_key": "sk_verified"})
    asyncio.run(run())


def test_migration_retries_safely_after_failed_or_ambiguous_lookup(tmp_path):
    from homeassistant.core import HomeAssistant

    from custom_components.gtfs_hub.client import APIError, StopSelectionError
    from custom_components.gtfs_hub.coordinator import BoardCoordinator

    async def run():
        hass = HomeAssistant(str(tmp_path))
        hass.config_entries = Mock()
        sub = SimpleNamespace(subentry_id="b", title="Board", data={"stop_id": "old", "stop_name": "Stop"})
        entry = Mock(pref_disable_polling=False, data={"instance_id": "source"}, subentries={"b": sub})
        client = AsyncMock()
        client.resolve_board.side_effect = [APIError("offline"), StopSelectionError("reused"), "sk_ok"]
        client.departures.return_value = {"departures": []}
        board = BoardCoordinator(hass, entry, sub, client)
        for _ in range(2):
            await board.async_manual_refresh()
            assert not board.last_update_success
            client.departures.assert_not_awaited()
            hass.config_entries.async_update_subentry.assert_not_called()
        assert board.selection_error == "reused"
        await board.async_manual_refresh()
        client.departures.assert_awaited_once_with("sk_ok", sub.data)
        assert board.last_update_success and board.selection_error is None
        hass.config_entries.async_update_subentry.assert_called_once_with(
            entry, sub, data={**sub.data, "stop_key": "sk_ok"},
        )
        await board.async_shutdown()
        await hass.async_stop()
    asyncio.run(run())

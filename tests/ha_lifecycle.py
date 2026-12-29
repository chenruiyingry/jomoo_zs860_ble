"""HA lifecycle regressions with a simulated BLE endpoint.

Run from the repository root with HA Core and its Bluetooth, USB, and
Supervisor component dependencies installed (verified on Core 2026.12.4):
    python -m unittest discover -s tests -p ha_lifecycle.py
Run test_ble_regression.py separately because it installs import stubs.
"""

import asyncio
from tempfile import TemporaryDirectory
from types import MappingProxyType, SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntries, ConfigEntry, current_entry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er, frame
from homeassistant.helpers.storage import get_internal_store_manager

from custom_components.jomoo_zs860_ble import (
    JomooBleClient,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.jomoo_zs860_ble.const import CONF_ADDRESS, DOMAIN


ADDRESS = "AA:BB:CC:DD:EE:FF"
TIMEOUT = 3
RETIRED_CARE_ACTIONS = (
    "rear_wash",
    "front_wash",
    "defecation_wash",
    "warm_air",
    "auto_rear_wash",
    "auto_front_wash",
)


class HomeAssistantLifecycleTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hass = HomeAssistant(self.enterContext(TemporaryDirectory()))
        frame.async_setup(self.hass)
        self.hass.config_entries = ConfigEntries(self.hass, {})
        dr.async_setup(self.hass)
        await get_internal_store_manager(self.hass).async_initialize()
        await self.hass.config_entries.async_initialize()
        await dr.async_load(self.hass, load_empty=True)
        await er.async_load(self.hass, load_empty=True)
        self.entry = self.make_entry(ADDRESS)
        # Call the integration lifecycle hooks directly. HA still owns background
        # tasks and registry state. Platform forwarding needs no live integrations.
        self.enterContext(
            patch.object(ConfigEntries, "async_forward_entry_setups", new_callable=AsyncMock)
        )
        self.enterContext(
            patch.object(
                ConfigEntries, "async_unload_platforms", new_callable=AsyncMock,
                return_value=True,
            )
        )
        self.connect = self.enterContext(
            patch.object(
                JomooBleClient, "async_connect", new_callable=AsyncMock,
                side_effect=HomeAssistantError("simulated BLE offline"),
            )
        )
        self.addAsyncCleanup(self.cleanup_integration)

    def make_entry(self, address):
        entry = ConfigEntry(
            domain=DOMAIN,
            version=1,
            minor_version=1,
            source="user",
            title="Test ZS860",
            unique_id=address,
            discovery_keys=MappingProxyType({}),
            subentries_data=(),
            data={CONF_ADDRESS: address},
            options={},
        )
        self.hass.config_entries._entries[entry.entry_id] = entry
        return entry

    async def setup_integration(self):
        token = current_entry.set(self.entry)
        try:
            async with asyncio.timeout(TIMEOUT):
                self.assertTrue(await async_setup_entry(self.hass, self.entry))
        finally:
            current_entry.reset(token)
        return self.hass.data[DOMAIN][self.entry.entry_id]

    async def cleanup_integration(self):
        if self.entry.entry_id in self.hass.data.get(DOMAIN, {}):
            await async_unload_entry(self.hass, self.entry)
        async with asyncio.timeout(TIMEOUT):
            await self.hass.async_block_till_done()

    async def test_offline_reconnect_does_not_block_ha_startup(self):
        coordinator = await self.setup_integration()
        task = coordinator.client._reconnect_task
        self.assertIsNotNone(task)
        async with asyncio.timeout(TIMEOUT):
            await self.hass.async_block_till_done()
        self.connect.assert_awaited()
        self.assertIn(task, self.entry._background_tasks)
        self.assertFalse(task.done())

    async def test_unload_cancels_in_flight_reconnect(self):
        entered = asyncio.Event()

        async def connect():
            entered.set()
            await asyncio.Future()

        self.connect.side_effect = connect
        coordinator = await self.setup_integration()
        task = coordinator.client._reconnect_task
        async with asyncio.timeout(TIMEOUT):
            await entered.wait()
            self.assertTrue(await async_unload_entry(self.hass, self.entry))
            await asyncio.gather(task, return_exceptions=True)
            await self.hass.async_block_till_done()
        self.assertTrue(task.cancelled())
        self.assertNotIn(task, self.entry._background_tasks)
        self.assertIsNone(coordinator.client._reconnect_task)
        self.assertNotIn(self.entry.entry_id, self.hass.data[DOMAIN])

    async def test_unload_cancels_status_refresh_and_disconnects_peer(self):
        coordinator = await self.setup_integration()
        client = coordinator.client
        peer = SimpleNamespace(is_connected=True, disconnect=AsyncMock())
        client._client = peer
        entered = asyncio.Event()

        async def query():
            entered.set()
            await asyncio.Future()

        with (
            patch.object(client, "async_query_state", side_effect=query),
            patch.object(client, "_cleanup_stale_connection", new_callable=AsyncMock),
        ):
            coordinator._handle_connectivity(True)
            task = coordinator._refresh_task
            async with asyncio.timeout(TIMEOUT):
                await entered.wait()
                self.assertTrue(await async_unload_entry(self.hass, self.entry))
            self.assertTrue(task.cancelled())
            self.assertIsNone(coordinator._refresh_task)
            self.assertFalse(client.connected)
            peer.disconnect.assert_awaited_once()

    async def test_setup_removes_only_legacy_buttons_owned_by_this_entry(self):
        registry = er.async_get(self.hass)
        other_address = "AA:BB:CC:DD:EE:00"
        other = self.make_entry(other_address)

        def entity(platform, key, entry=self.entry, address=ADDRESS, domain=DOMAIN):
            return registry.async_get_or_create(
                platform, domain, f"{address}_{key}", config_entry=entry
            ).entity_id

        retired = [entity("button", key) for key in RETIRED_CARE_ACTIONS[:-1]]
        kept = [
            *(entity("switch", key) for key in RETIRED_CARE_ACTIONS),
            entity("button", "stop"),
            entity("button", "men_quick_wash"),
            entity("button", "auto_front_wash", entry=other),
            entity("button", "rear_wash", entry=other, address=other_address),
            entity("button", "rear_wash", domain="other_integration"),
        ]

        await self.setup_integration()

        for entity_id in retired:
            with self.subTest(entity_id=entity_id):
                self.assertIsNone(registry.async_get(entity_id))
        for entity_id in kept:
            with self.subTest(entity_id=entity_id):
                self.assertIsNotNone(registry.async_get(entity_id))

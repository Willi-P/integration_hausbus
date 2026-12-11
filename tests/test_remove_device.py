import threading
from types import SimpleNamespace

from homeassistant.core import ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceEntry

from custom_components.hausbus import (HausbusConfig, async_remove_config_entry_device,
                                       async_setup)
from custom_components.hausbus.const import DOMAIN

from pyhausbus.de.hausbus.homeassistant.proxy.Schalter import Schalter

from .helpers import FakeHomeServer, GatewayTestCase, channel, schalter, taster


class ThreadHomeServer(FakeHomeServer):
    def __init__(self) -> None:
        super().__init__()
        self.forget_thread = None

    def forget_device(self, *a):
        self.forget_thread = threading.current_thread().name
        super().forget_device(*a)


class RemoveDeviceTest(GatewayTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake = ThreadHomeServer()
        self.gateway.home_server = self.fake
        self.entry.runtime_data = HausbusConfig(self.gateway)

    def device_entry(self, device_id: int):
        return DeviceEntry(f"dev-{device_id}", identifiers={(DOMAIN, str(device_id))})

    def hass_entry_id(self, device_id: int):
        return self.gateway.devices[str(device_id)].hass_device_entry_id

    async def test_remove_clears_state_and_forgets_in_executor(self):
        await self.deliver(0x10, [schalter(1), taster(2)])
        await self.deliver(0x11, [channel(Schalter, 0x11, 1, "Schalter 1")])
        entry_id = self.hass_entry_id(0x10)
        self.assertIn(entry_id, self.hass.data[DOMAIN])
        ok = await async_remove_config_entry_device(self.hass, self.entry, self.device_entry(0x10))
        self.assertTrue(ok)
        self.assertIn(("forget_device", 16), self.fake.calls)
        self.assertNotEqual(self.fake.forget_thread, threading.main_thread().name)
        self.assertNotIn("16", self.gateway.devices)
        self.assertNotIn("16", self.gateway.channels)
        self.assertEqual([k for k in self.gateway.registered_channels if self.device_of(k[0]) == 16], [])
        self.assertEqual(self.gateway.events, {})
        self.assertNotIn(entry_id, self.hass.data[DOMAIN])
        # the other device is untouched
        self.assertIn("17", self.gateway.devices)
        self.assertEqual(len(self.gateway.registered_channels), 1)

    async def test_device_that_sends_again_is_recreated(self):
        await self.deliver(0x10, [schalter(1), taster(2)])
        before = len(self.entities_of(16))
        await async_remove_config_entry_device(self.hass, self.entry, self.device_entry(0x10))
        # HA removes the entities together with the device
        for platform in self.platforms.values():
            platform.entities.clear()
            platform._unique_ids.clear()
        self.assertTrue(await self.deliver(0x10, [schalter(1), taster(2)]))
        self.assertEqual(len(self.platforms["switch"].entities), 1)
        self.assertEqual(len(self.platforms["EVENTS"].entities), 1)
        self.assertEqual(self.hass.duplicate_unique_ids, [])
        self.assertEqual(len(self.entities_of(16)), before)

    async def test_remove_unknown_device_returns_true(self):
        ok = await async_remove_config_entry_device(self.hass, self.entry, self.device_entry(0x99))
        self.assertTrue(ok)
        self.assertIn(("forget_device", 0x99), self.fake.calls)

    async def test_non_numeric_identifier_returns_false(self):
        device = DeviceEntry("dev-x", identifiers={(DOMAIN, "abc")})
        with self.assertLogs("custom_components.hausbus.gateway", "WARNING"):
            self.assertFalse(await async_remove_config_entry_device(self.hass, self.entry, device))
        self.assertNotIn("forget_device", [c[0] for c in self.fake.calls])

    async def test_foreign_identifier_returns_false(self):
        device = DeviceEntry("dev-y", identifiers={("other", "16")})
        self.assertFalse(await async_remove_config_entry_device(self.hass, self.entry, device))

    async def test_removed_device_is_no_longer_unavailable(self):
        await self.deliver(0x10, [schalter(1)])
        self.gateway.deviceAvailabilityChanged(16, False)
        await self.hass.drain()
        await self.gateway.removeDevice("16")
        self.assertNotIn(16, self.gateway._unavailable_devices)


class ServicesAfterUnloadTest(GatewayTestCase):
    async def test_services_refuse_a_closed_gateway(self):
        self.entry.runtime_data = HausbusConfig(self.gateway)
        await async_setup(self.hass, {})
        handlers = {s: h for _, s, h in self.hass.services.registered}
        await handlers["discover_devices"](ServiceCall({}))
        self.assertIn(("searchDevices",), self.fake.calls)
        self.gateway.close()
        for name in ("discover_devices", "reset_device"):
            with self.assertRaises(HomeAssistantError):
                await handlers[name](ServiceCall({"device_id": "x"}))

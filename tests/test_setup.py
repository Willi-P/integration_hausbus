import asyncio
import os
import threading
import unittest
from unittest import mock

from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.device_registry import DeviceEntry

import custom_components.hausbus as integration
from custom_components.hausbus import (async_remove_entry, async_setup, async_setup_entry,
                                       async_unload_entry)
from custom_components.hausbus import server as server_module
from custom_components.hausbus.const import CACHE_FILE_NAME, DATA_BROADCAST_IP, DOMAIN

from .helpers import DOMAINS, FakeHass, FakeHomeServer, _Config, make_config, make_module_id, schalter


class ThreadRecordingHomeServer(FakeHomeServer):
    """Records the calling thread per call and the platform callbacks known at addBusDeviceListener."""

    def __init__(self) -> None:
        super().__init__()
        self.threads: dict[str, str] = {}
        self.listener_keys_at_add: set | None = None

    def _rec(self, name: str, *args) -> None:
        self.threads[name] = threading.current_thread().name
        super()._rec(name, *args)

    def addBusDeviceListener(self, listener):
        self.listener_keys_at_add = set(listener._new_channel_listeners)
        super().addBusDeviceListener(listener)


class SetupTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.hass = FakeHass()
        self.addCleanup(self.hass.config.cleanup)
        self.entry = ConfigEntry(entry_id="entry1")
        self.hass.config_entries.entries.append(self.entry)
        self.fake = ThreadRecordingHomeServer()
        self.build_threads: list[str] = []

        def build(ip):
            self.build_threads.append(threading.current_thread().name)
            return self.fake

        patcher = mock.patch.object(integration, "build_home_server", side_effect=build)
        self.build_mock = patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self) -> None:
        for task in self.hass.tasks:
            task.cancel()
        await asyncio.gather(*self.hass.tasks, return_exceptions=True)

    async def _setup(self):
        self.assertTrue(await async_setup_entry(self.hass, self.entry))
        await asyncio.gather(*self.hass.tasks)
        return self.entry.runtime_data.gateway

    def names(self) -> list[str]:
        return [c[0] for c in self.fake.calls]

    async def test_home_server_built_in_executor_with_fixed_ip(self):
        self.hass.data[DOMAIN] = {DATA_BROADCAST_IP: "172.30.0.255"}
        await self._setup()
        self.assertEqual(self.build_mock.call_args.args, ("172.30.0.255",))
        self.assertEqual(len(self.build_threads), 1)
        self.assertNotEqual(self.build_threads[0], "MainThread")

    async def test_no_fixed_ip_passes_none(self):
        await self._setup()
        self.assertEqual(self.build_mock.call_args.args, (None,))

    async def test_fixed_ip_set_again_on_retry(self):
        self.hass.data[DOMAIN] = {DATA_BROADCAST_IP: "172.30.0.255"}
        self.build_mock.side_effect = [OSError("no broadcast interface found"), self.fake]
        with self.assertRaises(ConfigEntryNotReady):
            await async_setup_entry(self.hass, self.entry)
        await self._setup()
        self.assertEqual([c.args for c in self.build_mock.call_args_list],
                         [("172.30.0.255",), ("172.30.0.255",)])

    async def test_timeout_raises_not_ready(self):
        self.build_mock.side_effect = TimeoutError("UDP receive worker startup timed out")
        with self.assertRaises(ConfigEntryNotReady):
            await async_setup_entry(self.hass, self.entry)

    async def test_cache_loaded_from_config_dir_in_executor(self):
        await self._setup()
        self.assertIn(("load_cache", self.hass.config.path("hausbus_devices.json")), self.fake.calls)
        self.assertNotEqual(self.fake.threads["load_cache"], "MainThread")
        self.assertLess(self.names().index("load_cache"), self.names().index("addBusDeviceListener"))

    async def test_no_search_on_start_but_button_exists(self):
        await self._setup()
        self.assertNotIn("searchDevices", self.names())
        buttons = self.hass.platforms["button"].entities
        self.assertEqual([b.unique_id for b in buttons], ["hausbus_discovery_button"])

    async def test_button_searches_in_executor(self):
        await self._setup()
        await self.hass.platforms["button"].entities[0].async_press()
        self.assertIn(("searchDevices",), self.fake.calls)
        self.assertNotEqual(self.fake.threads["searchDevices"], "MainThread")

    async def test_listener_order(self):
        gateway = await self._setup()
        names = self.names()
        self.assertLess(names.index("addBusEventListener"), names.index("addBusDeviceListener"))
        self.assertLess(names.index("addBusDeviceListener"), names.index("replay_known_devices"))
        self.assertLess(names.index("replay_known_devices"), names.index("refresh_devices"))
        self.assertIn(("addBusDeviceListener", gateway), self.fake.calls)
        self.assertEqual(self.fake.listener_keys_at_add, set(DOMAINS))

    async def test_registry_ids_filter_and_tolerance(self):
        devices = self.hass.device_registry.devices
        devices["d1"] = DeviceEntry("d1", identifiers={("hausbus", "4660")}, config_entries={"entry1"})
        devices["d2"] = DeviceEntry("d2", identifiers={("hausbus", "abc")}, config_entries={"entry1"})
        devices["d3"] = DeviceEntry("d3", identifiers={("other", "5")}, config_entries={"entry1"})
        devices["d4"] = DeviceEntry("d4", identifiers={("hausbus", "7")}, config_entries={"entry2"})
        gateway = await self._setup()
        self.assertIn(("replay_known_devices", gateway, {4660}), self.fake.calls)
        self.assertIn(("refresh_devices", [4660]), self.fake.calls)

    async def test_registry_ids_sorted(self):
        devices = self.hass.device_registry.devices
        devices["d1"] = DeviceEntry("d1", identifiers={("hausbus", "30")}, config_entries={"entry1"})
        devices["d2"] = DeviceEntry("d2", identifiers={("hausbus", "4")}, config_entries={"entry1"})
        await self._setup()
        self.assertIn(("refresh_devices", [4, 30]), self.fake.calls)

    async def test_empty_registry_means_no_filter(self):
        gateway = await self._setup()
        self.assertIn(("replay_known_devices", gateway, None), self.fake.calls)
        self.assertIn(("refresh_devices", []), self.fake.calls)

    async def test_unload_sets_closed_and_removes_listeners_keeps_services(self):
        await async_setup(self.hass, {})
        gateway = await self._setup()
        self.assertTrue(await async_unload_entry(self.hass, self.entry))
        self.assertTrue(gateway.closed)
        self.assertIn(("removeBusDeviceListener", gateway), self.fake.calls)
        self.assertIn(("removeBusEventListener", gateway), self.fake.calls)
        self.assertTrue(self.hass.services.has_service(DOMAIN, "discover_devices"))
        self.assertTrue(self.hass.services.has_service(DOMAIN, "reset_device"))

    async def test_closed_gateway_ignores_delivery(self):
        gateway = await self._setup()
        gateway.close()
        result = await asyncio.to_thread(gateway.newDeviceDetected, 0x10, "Test", make_module_id(),
                                         make_config(0x10), [schalter(1)])
        self.assertIs(result, False)
        self.assertEqual(self.hass.platforms["switch"].entities, [])
        self.assertEqual(self.hass.device_registry.devices, {})

    async def test_remove_entry_shuts_down_before_deleting_cache(self):
        await self._setup()
        path = self.hass.config.path(CACHE_FILE_NAME)
        with open(path, "w") as f:
            f.write("{}")
        seen = {}
        self.fake.shutdown = lambda: seen.update(exists=os.path.exists(path),
                                                 thread=threading.current_thread().name)
        await async_remove_entry(self.hass, self.entry)
        self.assertEqual(seen["exists"], True)
        self.assertNotEqual(seen["thread"], "MainThread")
        self.assertFalse(os.path.exists(path))

    async def test_remove_entry_without_runtime_data_uses_singleton(self):
        del self.entry.runtime_data  # HA drops runtime_data on unload
        with mock.patch.object(server_module.HomeServer, "_instance", self.fake):
            await async_remove_entry(self.hass, self.entry)
        self.assertIn(("shutdown",), self.fake.calls)


class AsyncSetupTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.hass = FakeHass()
        self.addCleanup(self.hass.config.cleanup)

    async def test_stores_host_without_bus_handler(self):
        with mock.patch.object(server_module.BusHandler, "getInstance") as get_instance:
            self.assertTrue(await async_setup(self.hass, {DOMAIN: {"host": "172.30.0.255"}}))
        get_instance.assert_not_called()
        self.assertEqual(self.hass.data[DOMAIN][DATA_BROADCAST_IP], "172.30.0.255")

    async def test_discover_service_searches_in_executor(self):
        await async_setup(self.hass, {})
        fake = ThreadRecordingHomeServer()
        entry = ConfigEntry(entry_id="entry1")
        entry.runtime_data = mock.Mock()
        entry.runtime_data.gateway.home_server = fake
        entry.runtime_data.gateway.closed = False
        self.hass.config_entries.entries.append(entry)
        handler = next(r[2] for r in self.hass.services.registered if r[1] == "discover_devices")
        await handler(None)
        self.assertIn(("searchDevices",), fake.calls)
        self.assertNotEqual(fake.threads["searchDevices"], "MainThread")


class ServerModuleTest(unittest.IsolatedAsyncioTestCase):
    def test_build_sets_fixed_ip_before_home_server(self):
        order = []
        bus = mock.Mock()
        bus.setBroadcastIp.side_effect = lambda ip: order.append(("setBroadcastIp", ip))
        with mock.patch.object(server_module.BusHandler, "getInstance", return_value=bus), \
                mock.patch.object(server_module, "HomeServer",
                                  side_effect=lambda: order.append(("HomeServer",)) or "hs"):
            self.assertEqual(server_module.build_home_server("172.30.0.255"), "hs")
        self.assertEqual(order, [("setBroadcastIp", "172.30.0.255"), ("HomeServer",)])

    def test_build_without_ip_does_not_touch_bus_handler(self):
        with mock.patch.object(server_module.BusHandler, "getInstance") as get_instance, \
                mock.patch.object(server_module, "HomeServer", return_value="hs"):
            self.assertEqual(server_module.build_home_server(None), "hs")
        get_instance.assert_not_called()

    def _cache_file(self) -> str:
        config = _Config()
        self.addCleanup(config.cleanup)
        path = config.path(CACHE_FILE_NAME)
        with open(path, "w") as f:
            f.write("{}")
        return path

    def test_shutdown_uses_given_server(self):
        path = self._cache_file()
        given, fallback = FakeHomeServer(), FakeHomeServer()
        with mock.patch.object(server_module.HomeServer, "_instance", fallback):
            server_module.shutdown_and_delete_cache(given, path)
        self.assertEqual(given.calls, [("shutdown",)])
        self.assertEqual(fallback.calls, [])
        self.assertFalse(os.path.exists(path))

    def test_shutdown_falls_back_to_instance(self):
        path = self._cache_file()
        fallback = FakeHomeServer()
        with mock.patch.object(server_module.HomeServer, "_instance", fallback):
            server_module.shutdown_and_delete_cache(None, path)
        self.assertEqual(fallback.calls, [("shutdown",)])
        self.assertFalse(os.path.exists(path))

    def test_shutdown_failure_still_deletes_cache(self):
        path = self._cache_file()
        failing = FakeHomeServer()
        failing.shutdown = mock.Mock(side_effect=RuntimeError("boom"))
        with self.assertLogs(server_module.LOGGER, level="WARNING"):
            server_module.shutdown_and_delete_cache(failing, path)
        self.assertFalse(os.path.exists(path))

    def test_missing_file_and_no_server_tolerated(self):
        with mock.patch.object(server_module.HomeServer, "_instance", None):
            server_module.shutdown_and_delete_cache(None, "/nonexistent/dir/hausbus_devices.json")

    async def test_registry_device_ids(self):
        hass = FakeHass()
        self.addCleanup(hass.config.cleanup)
        devices = hass.device_registry.devices
        devices["d1"] = DeviceEntry("d1", identifiers={("hausbus", "4660")}, config_entries={"e1"})
        devices["d2"] = DeviceEntry("d2", identifiers={("hausbus", None)}, config_entries={"e1"})
        devices["d3"] = DeviceEntry("d3", identifiers={("hausbus", "x")}, config_entries={"e1"})
        devices["d4"] = DeviceEntry("d4", identifiers={("hausbus", "9")}, config_entries={"e2"})
        self.assertEqual(server_module.registry_device_ids(hass, ConfigEntry(entry_id="e1")), {4660})

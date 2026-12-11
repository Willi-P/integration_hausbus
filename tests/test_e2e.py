"""End-to-end: real library HomeServer + real gateway + integration setup/reload/remove.

Only the UDP transmit is replaced by a fake bus; the library threads (refresher, send queue)
run for real, with a tiny send interval. Waits poll until a condition holds (generous limit).
"""
import asyncio
import importlib.util
import json
import os
import threading
import time
import unittest
from unittest import mock

import pyhausbus
import pyhausbus.BusHandler as bus_module
import pyhausbus.HausBusUtils as U
import pyhausbus.SendQueue as sq
from pyhausbus.BusDataMessage import BusDataMessage
from pyhausbus.BusHandler import BusHandler
from pyhausbus.HomeServer import HomeServer
from pyhausbus.ResultWorker import ResultWorker
from pyhausbus.Templates import Templates

import custom_components.hausbus as integration
from custom_components.hausbus.const import CACHE_FILE_NAME
from homeassistant.config_entries import ConfigEntry

from .helpers import FakeHass

_SUPPORT = os.path.join(os.path.dirname(list(pyhausbus.__path__)[0]), "tests", "support.py")
support = None
if os.path.exists(_SUPPORT):
    _spec = importlib.util.spec_from_file_location("pyhausbus_lib_support", _SUPPORT)
    support = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(support)

WAIT_LIMIT = 10.0


class FakeBus:
    """Answers getModuleId/getRemoteObjects/getConfiguration for known devices."""

    def __init__(self) -> None:
        self.devices: dict[int, object] = {}
        self.sent: list[tuple[int, int, int]] = []
        self.lock = threading.Lock()

    def transmit(self, udp, targets) -> None:
        _, receiver, function_id, _ = support.parse_packet(bytes(udp))
        device_id, class_id = U.getDeviceId(receiver), U.getClassId(receiver)
        with self.lock:
            self.sent.append((device_id, class_id, function_id))
        device = self.devices.get(device_id)
        if class_id != 0 or device is None:
            return
        data = {2: device.module_id, 3: device.remote_objects, 5: device.configuration}.get(function_id)
        if data is None:
            return
        message = BusDataMessage(U.getObjectId(device_id, 0, 1), U.HOMESERVER_OBJECT_ID, data)
        for listener in list(BusHandler.getInstance().listeners):
            listener.busDataReceived(message)

    def snapshot(self) -> list[tuple[int, int, int]]:
        with self.lock:
            return list(self.sent)


@unittest.skipIf(support is None, "library test support not available")
class EndToEndTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        saved = (BusHandler._singleInstance, HomeServer._instance, ResultWorker._instance,
                 BusHandler.autostart_threads, list(BusHandler.listeners))
        self.addCleanup(self._restore, saved)
        BusHandler._singleInstance = None
        HomeServer._instance = None
        ResultWorker._instance = None
        BusHandler.listeners.clear()
        BusHandler.autostart_threads = False
        netifaces = mock.MagicMock()
        netifaces.AF_INET = 2
        netifaces.interfaces.return_value = ["eth0"]
        netifaces.ifaddresses.return_value = {2: [{
            "addr": "192.168.1.10", "netmask": "255.255.255.0", "broadcast": "192.168.1.255"}]}
        self.net = FakeBus()
        for patcher in (mock.patch.object(bus_module, "netifaces", netifaces),
                        mock.patch.object(sq, "MIN_SEND_INTERVAL", 0.005),
                        mock.patch.object(BusHandler, "_transmit",
                                          lambda bus, udp, targets: self.net.transmit(udp, targets))):
            patcher.start()
            self.addCleanup(patcher.stop)
        Templates.get_instance().wait_until_loaded()
        self.hass = FakeHass()
        self.addCleanup(self.hass.config.cleanup)
        self.entry = ConfigEntry(entry_id="e1")
        self.hass.config_entries.entries.append(self.entry)
        # A: in cache and registry; B: registry only; C: cache only
        self.dev_a = support.make_device(0x100, [(1, 19), (1, 16)])
        self.dev_b = support.make_device(0x200, [(2, 19)])
        self.dev_c = support.make_device(0x300, [(3, 19)])
        for device in (self.dev_a, self.dev_b, self.dev_c):
            self.net.devices[device.device_id] = device
        self.path = self.hass.config.path(CACHE_FILE_NAME)
        support.write_cache(self.path, [self.dev_a, self.dev_c])
        for device in (self.dev_a, self.dev_b):
            self.hass.device_registry.async_get_or_create(
                "e1", {("hausbus", str(device.device_id))}, "x", "m", "n")

    async def asyncTearDown(self) -> None:
        if HomeServer._instance is not None:
            HomeServer._instance.shutdown()

    @staticmethod
    def _restore(saved) -> None:
        (BusHandler._singleInstance, HomeServer._instance, ResultWorker._instance,
         BusHandler.autostart_threads) = saved[:4]
        BusHandler.listeners[:] = saved[4]

    def _start_threads(self) -> None:
        server = HomeServer._instance
        server._refresher.start()
        server.bushandler._send_queue.start()

    async def _wait(self, condition) -> bool:
        end = time.monotonic() + WAIT_LIMIT
        while time.monotonic() < end:
            await asyncio.sleep(0.02)
            if condition():
                return True
        return False

    def _polled(self, device_id: int, from_index: int = 0) -> bool:
        return any(s[:2] == (device_id, 19) for s in self.net.snapshot()[from_index:])

    @staticmethod
    def _devices(gateway) -> set[int]:
        return {U.getDeviceId(key[0]) for key in gateway.registered_channels}

    def _cache_ids(self) -> list[str]:
        with open(self.path) as f:
            return sorted(json.load(f)["devices"])

    async def _setup_entry(self):
        self.assertTrue(await integration.async_setup_entry(self.hass, self.entry))
        await asyncio.gather(*self.hass.tasks)
        return self.entry.runtime_data.gateway

    async def test_setup_reload_remove_and_delete(self):
        await integration.async_setup(self.hass, {})
        gateway = await self._setup_entry()
        self._start_threads()
        self.assertTrue(await self._wait(lambda: self._polled(0x100) and self._polled(0x200)),
                        "status polls for A and B")
        # no getModuleId broadcast; exactly one read per known device (the start ping is function 127)
        sent = self.net.snapshot()
        self.assertEqual([s for s in sent if s[0] == 0 and s[2] != 127], [])
        self.assertEqual(sorted(s[0] for s in sent if s[1] == 0 and s[2] == 2), [0x100, 0x200])
        devices = self._devices(gateway)
        self.assertIn(0x100, devices)
        self.assertIn(0x200, devices)
        self.assertNotIn(0x300, devices)  # in the cache but not in the registry
        self.assertTrue(await self._wait(lambda: self._cache_ids() == [str(0x100), str(0x200)]))
        self.assertEqual(self.hass.duplicate_unique_ids, [])
        # reload: replay from the cache, one status poll per object, no new reads
        before = len(self.net.snapshot())
        self.assertTrue(await integration.async_unload_entry(self.hass, self.entry))
        self.hass.platforms.clear()
        gateway = await self._setup_entry()
        self.assertTrue(await self._wait(lambda: self._devices(gateway) >= {0x100, 0x200}))
        self.assertTrue(await self._wait(
            lambda: self._polled(0x100, before) and self._polled(0x200, before)))
        self.assertEqual(self.hass.duplicate_unique_ids, [])
        # remove device A
        registry_a = next(d for d in self.hass.device_registry.devices.values()
                          if ("hausbus", str(0x100)) in d.identifiers)
        self.assertTrue(await integration.async_remove_config_entry_device(
            self.hass, self.entry, registry_a))
        self.assertEqual(self._cache_ids(), [str(0x200)])
        # unload and remove the entry: cache deleted, HomeServer gone
        self.assertTrue(await integration.async_unload_entry(self.hass, self.entry))
        del self.entry.runtime_data
        await integration.async_remove_entry(self.hass, self.entry)
        self.assertFalse(os.path.exists(self.path))
        self.assertIsNone(HomeServer._instance)

    async def test_first_install_discovers_device_heard_before_setup(self):
        os.remove(self.path)
        self.hass.device_registry.devices.clear()
        self.hass.device_registry._by_identifier.clear()
        server = HomeServer()  # as built by the config flow
        self._start_threads()
        message = BusDataMessage(U.getObjectId(0x100, 0, 1), U.HOMESERVER_OBJECT_ID, self.dev_a.module_id)
        for listener in list(BusHandler.getInstance().listeners):
            listener.busDataReceived(message)
        self.assertTrue(await self._wait(lambda: server._refresher.is_read_ok(0x100)))
        self.assertFalse(os.path.exists(self.path))
        await integration.async_setup(self.hass, {})
        gateway = await self._setup_entry()
        self.assertTrue(await self._wait(lambda: self._polled(0x100)))
        self.assertIn(0x100, self._devices(gateway))
        self.assertTrue(await self._wait(lambda: os.path.exists(self.path) and self._cache_ids() == [str(0x100)]))

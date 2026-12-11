"""Fakes shared by the integration tests (Home Assistant, HomeServer, BusHandler)."""
from __future__ import annotations

import asyncio
import itertools
import tempfile
import threading
import unittest
from types import SimpleNamespace
from typing import Any

import pyhausbus.HausBusUtils as HausBusUtils
from pyhausbus.BusHandler import BusHandler
from pyhausbus.DeviceCache import CachedDevice
from pyhausbus.SendQueue import current_priority
from pyhausbus.de.hausbus.homeassistant.proxy.Dimmer import Dimmer
from pyhausbus.de.hausbus.homeassistant.proxy.Rollladen import Rollladen
from pyhausbus.de.hausbus.homeassistant.proxy.Schalter import Schalter
from pyhausbus.de.hausbus.homeassistant.proxy.Taster import Taster
from pyhausbus.de.hausbus.homeassistant.proxy.Temperatursensor import Temperatursensor

from homeassistant.helpers.device_registry import DeviceEntry

from custom_components.hausbus.gateway import HausbusGateway

DOMAINS = ["light", "switch", "cover", "sensor", "number", "binary_sensor", "button", "EVENTS"]


class FakeDeviceRegistry:
    def __init__(self) -> None:
        self.devices: dict[str, DeviceEntry] = {}
        self._by_identifier: dict[Any, str] = {}
        self._ids = itertools.count(1)

    def async_get_or_create(self, config_entry_id, identifiers, manufacturer, model, name,
                            sw_version=None, hw_version=None) -> DeviceEntry:
        identifiers = set(identifiers)
        existing = next((self._by_identifier[i] for i in identifiers if i in self._by_identifier), None)
        if existing is None:
            existing = f"dev{next(self._ids)}"
            self.devices[existing] = DeviceEntry(existing, identifiers=identifiers,
                                                 config_entries={config_entry_id},
                                                 sw_version=None, hw_version=None)
            for ident in identifiers:
                self._by_identifier[ident] = existing
        entry = self.devices[existing]
        entry.config_entries.add(config_entry_id)
        entry.manufacturer, entry.model, entry.name = manufacturer, model, name
        # like HA: versions not passed are left unchanged
        if sw_version is not None:
            entry.sw_version = sw_version
        if hw_version is not None:
            entry.hw_version = hw_version
        return entry

    def async_get_device(self, identifiers, connections=None):
        for ident in identifiers:
            if ident in self._by_identifier:
                return self.devices[self._by_identifier[ident]]
        return None

    def async_update_device(self, device_id, **changes):
        entry = self.devices[device_id]
        for key, value in changes.items():
            setattr(entry, key, value)
        return entry


class FakePlatform:
    """Add-entities callback of one domain; mimics HA (duplicate unique_ids are rejected)."""

    def __init__(self, domain: str, hass: "FakeHass", block: asyncio.Event | None = None) -> None:
        self.domain = domain
        self.hass = hass
        self.entities: list[Any] = []
        self.block = block
        # called with each entity after it was added (e.g. to close the gateway mid-delivery)
        self.on_add = None
        self._unique_ids: set[str] = set()

    async def __call__(self, entity) -> None:
        if self.block is not None:
            await self.block.wait()
        unique_id = entity.unique_id
        if unique_id is not None and unique_id in self._unique_ids:
            self.hass.duplicate_unique_ids.append((self.domain, unique_id))
            return
        if unique_id is not None:
            self._unique_ids.add(unique_id)
        # unique_id None is accepted here (HA would reject it for registry-backed entities)
        entity.hass = self.hass
        entity.entity_id = f"{self.domain}.{unique_id}"
        await entity.async_added_to_hass()
        self.entities.append(entity)
        if self.on_add is not None:
            self.on_add(entity)


class _Config:
    def __init__(self) -> None:
        self._dir = tempfile.TemporaryDirectory()

    def cleanup(self) -> None:
        self._dir.cleanup()

    def path(self, name: str = "") -> str:
        return f"{self._dir.name}/{name}" if name else self._dir.name


class _Services:
    def __init__(self) -> None:
        self.registered: list[tuple] = []

    def async_register(self, domain, service, handler, *args, **kwargs) -> None:
        self.registered.append((domain, service, handler))

    def has_service(self, domain, service) -> bool:
        return any(r[:2] == (domain, service) for r in self.registered)


class _Bus:
    def __init__(self) -> None:
        self.fired: list[tuple] = []

    def async_fire(self, event_type, event_data=None) -> None:
        self.fired.append((event_type, event_data))

    def async_listen(self, *args, **kwargs):
        return lambda: None


class _ConfigEntries:
    def __init__(self, hass: "FakeHass") -> None:
        self.hass = hass
        self.entries: list[Any] = []
        self.forwarded: list[list[str]] = []

    async def async_forward_entry_setups(self, entry, platforms) -> None:
        names = [str(getattr(p, "value", p)) for p in platforms]
        self.forwarded.append(names)
        gateway = entry.runtime_data.gateway
        for name in names:
            platform = FakePlatform(name, self.hass)
            self.hass.platforms[name] = platform
            # event.py registers its callback under "EVENTS", not "event"
            gateway.register_platform_add_channel_callback(platform, "EVENTS" if name == "event" else name)

    async def async_unload_platforms(self, entry, platforms) -> bool:
        return True

    def async_entries(self, domain=None) -> list:
        return list(self.entries)


class FakeHass:
    """Must be created inside a running event loop."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        # thread that runs the loop; async_write_ha_state is rejected from any other thread
        self.loop_thread_id = threading.get_ident()
        self.data: dict = {}
        self.device_registry = FakeDeviceRegistry()
        self.config = _Config()
        self.services = _Services()
        self.bus = _Bus()
        self.config_entries = _ConfigEntries(self)
        self.platforms: dict[str, FakePlatform] = {}
        self.duplicate_unique_ids: list[tuple] = []
        self.executor_calls: list[str] = []
        self.tasks: list[asyncio.Task] = []

    async def drain(self) -> None:
        """Run callbacks queued with call_soon_threadsafe on the loop thread."""
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    def async_add_executor_job(self, fn, *args):
        def run():
            self.executor_calls.append(threading.current_thread().name)
            return fn(*args)
        return self.loop.run_in_executor(None, run)

    def async_create_task(self, coro, *args, **kwargs):
        task = self.loop.create_task(coro)
        self.tasks.append(task)
        return task


class FakeHomeServer:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.unavailable: set[int] = set()

    def unavailable_device_ids(self):
        self._rec("unavailable_device_ids")
        return frozenset(self.unavailable)

    def _rec(self, name: str, *args) -> None:
        self.calls.append((name, *args))

    def addBusEventListener(self, *a): self._rec("addBusEventListener", *a)
    def removeBusEventListener(self, *a): self._rec("removeBusEventListener", *a)
    def addBusDeviceListener(self, *a): self._rec("addBusDeviceListener", *a)
    def removeBusDeviceListener(self, *a): self._rec("removeBusDeviceListener", *a)
    def replay_known_devices(self, *a): self._rec("replay_known_devices", *a)
    def refresh_devices(self, *a): self._rec("refresh_devices", *a)
    def forget_device(self, *a): self._rec("forget_device", *a)
    def load_cache(self, *a): self._rec("load_cache", *a)
    def searchDevices(self, *a): self._rec("searchDevices", *a)
    def shutdown(self, *a): self._rec("shutdown", *a)

    def is_internal_device(self, deviceId: int) -> bool:
        return deviceId in HausBusUtils.INTERNAL_DEVICE_IDS


class RecordingBusHandler:
    """Set as BusHandler._singleInstance; records (receiver object id, function id, priority)."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, int, int]] = []

    def sendData(self, data, debug) -> None:
        receiver = HausBusUtils.bytesToDWord(data, [6])
        self.sent.append((receiver, data[12], current_priority()))

    def priority(self, level):  # same shape as BusHandler.priority
        from pyhausbus.SendQueue import priority
        return priority(level)


def make_config(device_id: int, startup_delay: int = 0, fcke: int = 0x18):
    return CachedDevice(device_id, "Test", 0, 2, 7, "HBC", fcke, startup_delay, (), 0.0).to_configuration()


def make_module_id(minor_release: int = 7):
    return CachedDevice(0x10, "Test", 0, 2, minor_release, "HBC", 0x18, 0, (), 0.0).to_module_id()


def channel(cls, device_id: int, instance: int, name: str):
    proxy = cls(HausBusUtils.getObjectId(device_id, cls.CLASS_ID, instance))
    proxy.setName(name)
    return proxy


def schalter(i: int): return channel(Schalter, 0x10, i, f"Schalter {i}")
def dimmer(i: int): return channel(Dimmer, 0x10, i, f"Dimmer {i}")
def taster(i: int): return channel(Taster, 0x10, i, f"Taster {i}")
def rollladen(i: int): return channel(Rollladen, 0x10, i, f"Rollladen {i}")
def temperatursensor(i: int): return channel(Temperatursensor, 0x10, i, f"Temperatursensor {i}")


class GatewayTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from homeassistant.config_entries import ConfigEntry
        self._saved_instance = BusHandler._singleInstance
        self.bus = RecordingBusHandler()
        BusHandler._singleInstance = self.bus
        self.hass = FakeHass()
        self.fake = FakeHomeServer()
        self.entry = ConfigEntry(entry_id="entry1")
        self.hass.config_entries.entries.append(self.entry)
        self.gateway = HausbusGateway(self.hass, self.entry, self.fake)
        self.platforms: dict[str, FakePlatform] = {}
        for domain in DOMAINS:
            self.platforms[domain] = FakePlatform(domain, self.hass)
            self.gateway.register_platform_add_channel_callback(self.platforms[domain], domain)

    async def asyncTearDown(self) -> None:
        BusHandler._singleInstance = self._saved_instance
        self.hass.config.cleanup()

    async def deliver(self, device_id: int, channels: list, startup_delay: int = 0,
                      minor_release: int = 7) -> bool:
        return await asyncio.to_thread(
            self.gateway.newDeviceDetected, device_id, "Test", make_module_id(minor_release),
            make_config(device_id, startup_delay), channels)

    def module_id(self, minor_release: int = 7):
        return make_module_id(minor_release)

    def config(self, device_id: int, startup_delay: int = 0):
        return make_config(device_id, startup_delay)

    def msg(self, object_id: int, data):
        from pyhausbus.BusDataMessage import BusDataMessage
        return BusDataMessage(object_id, HausBusUtils.HOMESERVER_OBJECT_ID, data)

    def entities_of(self, device_id: int) -> list:
        key = str(device_id)
        found = list(self.gateway.channels.get(key, {}).values())
        found += [e for oid, e in self.gateway.events.items() if HausBusUtils.getDeviceId(oid) == device_id]
        return found

    def device_of(self, key: int) -> int:
        return HausBusUtils.getDeviceId(key)

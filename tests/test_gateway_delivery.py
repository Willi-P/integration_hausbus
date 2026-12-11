import asyncio
import threading
from unittest import mock

import custom_components.hausbus.gateway as gateway_module
from pyhausbus.ObjectId import ObjectId
from pyhausbus.de.hausbus.homeassistant.proxy.Schalter import Schalter
from pyhausbus.de.hausbus.homeassistant.proxy.dimmer.data.EvOff import EvOff as DimmerEvOff
from pyhausbus.de.hausbus.homeassistant.proxy.schalter.data.EvOff import EvOff as SchalterEvOff
from pyhausbus.de.hausbus.homeassistant.proxy.schalter.data.Status import Status as SchalterStatus
from pyhausbus.de.hausbus.homeassistant.proxy.schalter.params.EState import EState as SchalterEState
from pyhausbus.de.hausbus.homeassistant.proxy.taster.data.EvFree import EvFree
from pyhausbus.de.hausbus.homeassistant.proxy.taster.params.EState import EState as TasterEState

from custom_components.hausbus.const import DOMAIN

from .helpers import GatewayTestCase, channel, dimmer, schalter, taster


class GatewayDeliveryTest(GatewayTestCase):
    def registry_entry(self, device_id: int):
        return self.hass.device_registry.async_get_device({(DOMAIN, str(device_id))})

    async def test_delivery_creates_entities_once(self):
        for _ in range(2):
            self.assertTrue(await self.deliver(0x10, [schalter(1), taster(2)]))
        self.assertEqual(self.hass.duplicate_unique_ids, [])
        self.assertEqual(sorted(e.unique_id for e in self.platforms["switch"].entities), ["16-schalter-1"])
        self.assertEqual(
            len(self.platforms["binary_sensor"].entities) + len(self.platforms["EVENTS"].entities), 2)
        self.assertEqual(len(self.entities_of(0x10)), 3)

    async def test_registered_channels_keyed_by_object_id_and_domain(self):
        sw, ts = schalter(1), taster(2)
        self.assertTrue(await self.deliver(0x10, [sw, ts]))
        keys = set(self.gateway.registered_channels)
        self.assertEqual(keys, {(sw.getObjectId(), "switch"), (ts.getObjectId(), "binary_sensor"),
                                (ts.getObjectId(), "event")})
        self.assertIs(self.gateway.registered_channels[(ts.getObjectId(), "event")],
                      self.gateway.get_event_entity(ts.getObjectId()))
        self.assertIs(self.gateway.registered_channels[(sw.getObjectId(), "switch")],
                      self.gateway.get_channel(ObjectId(sw.getObjectId())))
        self.assertEqual(self.hass.data[DOMAIN][self.registry_entry(0x10).id], {"inputs": ["Taster 2"]})

    async def test_parallel_deliveries_are_serialized(self):
        self.platforms["switch"].block = asyncio.Event()
        both = asyncio.gather(self.deliver(0x10, [schalter(1)]), self.deliver(0x10, [schalter(1)]))
        await asyncio.sleep(0.05)
        self.platforms["switch"].block.set()
        self.assertEqual(await both, [True, True])
        self.assertEqual(self.hass.duplicate_unique_ids, [])
        self.assertEqual(len(self.platforms["switch"].entities), 1)

    async def test_timeout_returns_false_and_no_duplicate_later(self):
        with mock.patch.object(gateway_module, "DELIVERY_TIMEOUT", 0.1):
            self.platforms["switch"].block = asyncio.Event()
            with self.assertLogs(gateway_module.LOGGER, "WARNING"):
                self.assertFalse(await self.deliver(0x10, [schalter(1)]))
            self.platforms["switch"].block.set()
            await asyncio.sleep(0.05)
            self.assertTrue(await self.deliver(0x10, [schalter(1)]))
        self.assertEqual(len(self.platforms["switch"].entities), 1)
        self.assertEqual(self.hass.duplicate_unique_ids, [])

    async def test_close_during_delivery_adds_nothing_more(self):
        self.platforms["switch"].on_add = lambda entity: self.gateway.close()
        self.assertFalse(await self.deliver(0x10, [schalter(1), schalter(2)]))
        self.assertEqual([e.unique_id for e in self.platforms["switch"].entities], ["16-schalter-1"])
        self.assertTrue(self.gateway.closed)

    async def test_closed_before_delivery_touches_nothing(self):
        self.gateway.close()
        self.assertFalse(await self.deliver(0x10, [schalter(1)]))
        self.assertEqual(self.gateway.devices, {})
        self.assertEqual(self.hass.device_registry.devices, {})

    async def test_device_info_updated_in_registry(self):
        self.assertTrue(await self.deliver(0x10, [schalter(1)], minor_release=7))
        self.assertTrue(self.registry_entry(0x10).sw_version.endswith("7"))
        with mock.patch.object(self.hass.device_registry, "async_update_device",
                               wraps=self.hass.device_registry.async_update_device) as update:
            self.assertTrue(await self.deliver(0x10, [schalter(1)], minor_release=8))
        update.assert_called_once()
        self.assertTrue(update.call_args.kwargs["sw_version"].endswith("8"))
        entry = self.registry_entry(0x10)
        self.assertTrue(entry.sw_version.endswith("8"))
        self.assertEqual(entry.model, "Test")
        self.assertEqual(entry.hw_version, "Test")
        self.assertTrue(self.gateway.devices["16"].software_version.endswith("8"))
        self.assertEqual(len(self.hass.device_registry.devices), 1)

    async def test_registry_manufacturer_equals_device_info(self):
        self.assertTrue(await self.deliver(0x10, [schalter(1)]))
        self.assertEqual(self.registry_entry(0x10).manufacturer,
                         self.gateway.devices["16"].device_info["manufacturer"])
        self.assertEqual(self.registry_entry(0x10).manufacturer, "Haus-Bus.de")

    async def test_no_status_request_on_delivery(self):
        self.assertTrue(await self.deliver(0x10, [schalter(1), dimmer(2), taster(3)]))
        self.assertEqual(self.bus.sent, [])

    async def assert_first_write(self, entity, event, value):
        await self.hass.drain()
        writes = entity._writes
        entity.handle_event(event)
        await self.hass.drain()
        self.assertEqual(entity._writes, writes + 1)
        return value(entity)

    async def test_initial_state_none_and_first_false_writes(self):
        self.assertTrue(await self.deliver(0x10, [schalter(1), dimmer(2), taster(3)]))
        sw = self.platforms["switch"].entities[0]
        light = self.platforms["light"].entities[0]
        binary = self.platforms["binary_sensor"].entities[0]
        for entity in (sw, light, binary):
            self.assertIsNone(entity.is_on)
        self.assertIs(await self.assert_first_write(sw, SchalterEvOff(), lambda e: e.is_on), False)
        self.assertIs(await self.assert_first_write(light, DimmerEvOff(), lambda e: e.is_on), False)
        self.assertIs(await self.assert_first_write(binary, EvFree(TasterEState.RELEASED), lambda e: e.is_on),
                      False)

    async def test_number_initial_state_none_and_first_off_writes(self):
        regler = channel(Schalter, 0x11, 1, "Schalter 1")
        self.assertTrue(await self.deliver(0x11, [regler], startup_delay=1))
        control = self.platforms["number"].entities[0]
        self.assertIsNone(control.native_value)
        status = SchalterStatus(SchalterEState.OFF, 0, 0, 0)
        self.assertEqual(await self.assert_first_write(control, status, lambda e: e.native_value), 0)


class DeliveryThreadTest(GatewayTestCase):
    async def test_platform_callbacks_run_on_loop_thread(self):
        threads = []
        self.platforms["switch"].on_add = lambda entity: threads.append(threading.get_ident())
        self.assertTrue(await self.deliver(0x10, [schalter(1)]))
        self.assertEqual(threads, [self.hass.loop_thread_id])


class GatewayStartTest(GatewayTestCase):
    async def test_start_failing_midway_removes_listeners(self):
        def fail(*args):
            raise RuntimeError("replay failed")
        self.fake.replay_known_devices = fail
        with self.assertRaises(RuntimeError):
            self.gateway.start(None, [])
        self.assertTrue(self.gateway.closed)
        names = [c[0] for c in self.fake.calls]
        self.assertEqual(names, ["addBusEventListener", "addBusDeviceListener", "unavailable_device_ids",
                                 "removeBusEventListener", "removeBusDeviceListener"])

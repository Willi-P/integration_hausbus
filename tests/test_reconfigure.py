import asyncio

from pyhausbus.ObjectId import ObjectId
from pyhausbus.de.hausbus.homeassistant.proxy.schalter.data.EvOff import EvOff as SchalterEvOff

from pyhausbus.de.hausbus.homeassistant.proxy.Schalter import Schalter

from .helpers import GatewayTestCase, channel, rollladen, schalter, taster

DOMAIN_LOGGER = "custom_components.hausbus.gateway"


class ReconfigureTest(GatewayTestCase):
    async def test_switch_to_number_on_startup_delay_change(self):
        await self.deliver(0x10, [schalter(1)], startup_delay=0)
        old = self.platforms["switch"].entities[0]
        with self.assertLogs(DOMAIN_LOGGER, "INFO") as logs:
            await self.deliver(0x10, [schalter(1)], startup_delay=1)
        new = self.platforms["number"].entities[0]
        self.assertFalse(old.available)
        self.assertTrue(new.available)
        self.assertIs(self.gateway.get_channel(ObjectId(schalter(1).getObjectId())), new)
        self.assertEqual(self.hass.duplicate_unique_ids, [])  # same unique_id, other domain
        text = "\n".join(logs.output)
        self.assertIn("16", text)
        self.assertIn(str(schalter(1).getObjectId()), text)
        self.assertIn("switch", text)
        self.assertIn("number", text)
        writes = old._writes
        self.gateway.busDataReceived(self.msg(schalter(1).getObjectId(), SchalterEvOff()))
        await self.hass.drain()
        self.assertEqual(old._writes, writes)  # the old entity gets no events any more

    async def test_rollo_switch(self):
        await self.deliver(0x10, [schalter(1), schalter(2)], startup_delay=0)
        olds = list(self.platforms["switch"].entities)
        with self.assertLogs(DOMAIN_LOGGER, "INFO"):
            await self.deliver(0x10, [rollladen(1)], startup_delay=2)
        covers = self.platforms["cover"].entities
        self.assertEqual(len(covers), 1)
        self.assertTrue(covers[0].available)
        self.assertTrue(all(not e.available for e in olds))
        self.assertEqual(self.hass.device_registry.async_get_device(
            {("hausbus", "16")}).model, "2-fach Rollos")

    async def test_dropped_channel_becomes_unavailable_not_deleted(self):
        await self.deliver(0x10, [schalter(1), schalter(2)])
        dropped = self.platforms["switch"].entities[1]
        with self.assertLogs(DOMAIN_LOGGER, "INFO"):
            await self.deliver(0x10, [schalter(1)])
        self.assertFalse(dropped.available)
        self.assertTrue(self.platforms["switch"].entities[0].available)
        self.assertEqual(len(self.platforms["switch"].entities), 2)  # nothing deleted
        self.assertIn((schalter(2).getObjectId(), "switch"), self.gateway.registered_channels)
        self.assertIsNone(self.gateway.get_channel(ObjectId(schalter(2).getObjectId())))

    async def test_dropped_event_entity_gets_no_events(self):
        await self.deliver(0x10, [taster(1)])
        event = self.platforms["EVENTS"].entities[0]
        with self.assertLogs(DOMAIN_LOGGER, "INFO"):
            await self.deliver(0x10, [])
        self.assertFalse(event.available)
        self.assertIsNone(self.gateway.get_event_entity(taster(1).getObjectId()))

    async def test_returning_channel_reuses_entity(self):
        await self.deliver(0x10, [schalter(1), schalter(2)])
        entity = self.platforms["switch"].entities[1]
        with self.assertLogs(DOMAIN_LOGGER, "INFO"):
            await self.deliver(0x10, [schalter(1)])
        self.assertFalse(entity.available)
        await self.deliver(0x10, [schalter(1), schalter(2)])
        self.assertTrue(entity.available)
        self.assertIs(self.gateway.get_channel(ObjectId(schalter(2).getObjectId())), entity)
        self.assertEqual(len(self.platforms["switch"].entities), 2)
        self.assertEqual(self.hass.duplicate_unique_ids, [])

    async def test_other_devices_are_untouched(self):
        await self.deliver(0x10, [schalter(1)])
        await self.deliver(0x11, [channel(Schalter, 0x11, 1, "Schalter 1")])
        await self.deliver(0x10, [])
        by_device = {e.unique_id: e.available for e in self.platforms["switch"].entities}
        self.assertEqual(by_device, {"16-schalter-1": False, "17-schalter-1": True})


class AvailabilityTest(GatewayTestCase):
    async def test_exhausted_then_alive(self):
        await self.deliver(0x10, [schalter(1), taster(2)])
        entities = self.entities_of(0x10)
        self.assertEqual(len(entities), 3)
        await self.hass.drain()
        writes = [e._writes for e in entities]
        self.gateway.deviceAvailabilityChanged(0x10, False)
        await asyncio.sleep(0)
        self.assertTrue(all(not e.available for e in entities))
        self.gateway.deviceAvailabilityChanged(0x10, True)
        await asyncio.sleep(0)
        self.assertTrue(all(e.available for e in entities))
        self.assertEqual([e._writes for e in entities], [w + 2 for w in writes])

    async def test_availability_from_refresher_thread_writes_on_loop(self):
        await self.deliver(0x10, [schalter(1)])
        await asyncio.to_thread(self.gateway.deviceAvailabilityChanged, 0x10, False)
        await self.hass.drain()
        self.assertFalse(self.platforms["switch"].entities[0].available)

    async def test_other_device_not_affected(self):
        await self.deliver(0x10, [schalter(1)])
        await self.deliver(0x11, [channel(Schalter, 0x11, 1, "Schalter 1")])
        self.gateway.deviceAvailabilityChanged(0x10, False)
        await asyncio.sleep(0)
        self.assertEqual([e.available for e in self.platforms["switch"].entities], [False, True])

    async def test_closed_gateway_ignores_availability(self):
        await self.deliver(0x10, [schalter(1)])
        self.gateway.close()
        self.gateway.deviceAvailabilityChanged(0x10, False)
        await asyncio.sleep(0)
        self.assertTrue(self.platforms["switch"].entities[0].available)

    async def test_alive_report_then_delivery_returns_to_available(self):
        # R1: after a reported exhaustion a successful refresh reports "alive" first, then delivers
        await self.deliver(0x10, [schalter(1)])
        self.gateway.deviceAvailabilityChanged(0x10, False)
        await asyncio.sleep(0)
        entity = self.platforms["switch"].entities[0]
        self.assertFalse(entity.available)
        self.gateway.deviceAvailabilityChanged(0x10, True)
        await self.deliver(0x10, [schalter(1)])
        await self.hass.drain()
        self.assertTrue(entity.available)

    async def test_delivery_without_alive_keeps_device_unavailable(self):
        await self.deliver(0x10, [schalter(1)])
        self.gateway.deviceAvailabilityChanged(0x10, False)
        await self.deliver(0x10, [schalter(1), schalter(2)])  # e.g. replay: no proof of life
        self.assertTrue(all(not e.available for e in self.platforms["switch"].entities))

    async def new_gateway(self):
        from custom_components.hausbus.gateway import HausbusGateway
        second = HausbusGateway(self.hass, self.entry, self.fake)
        platform = self.platforms["switch"].__class__("switch", self.hass)
        second.register_platform_add_channel_callback(platform, "switch")
        return second, platform

    async def test_report_between_close_and_new_start_is_not_lost(self):
        await self.deliver(0x10, [schalter(1)])
        self.gateway.close()
        self.gateway.deviceAvailabilityChanged(0x10, False)  # reported to the closed gateway
        self.fake.unavailable.add(0x10)                      # the library state
        second, platform = await self.new_gateway()
        second.start(None, [])
        await asyncio.to_thread(
            second.newDeviceDetected, 0x10, "Test", self.module_id(), self.config(0x10), [schalter(1)])
        self.assertFalse(platform.entities[0].available)
        second.deviceAvailabilityChanged(0x10, True)
        await asyncio.sleep(0)
        self.assertTrue(platform.entities[0].available)

    async def test_alive_between_close_and_new_start_is_not_lost(self):
        self.gateway.close()
        self.gateway.deviceAvailabilityChanged(0x10, True)  # library state: not unavailable
        second, platform = await self.new_gateway()
        second.start(None, [])
        await asyncio.to_thread(
            second.newDeviceDetected, 0x10, "Test", self.module_id(), self.config(0x10), [schalter(1)])
        self.assertTrue(platform.entities[0].available)

    async def test_unavailable_state_is_read_after_listener_registration(self):
        self.gateway.start(None, [])
        names = [c[0] for c in self.fake.calls]
        self.assertLess(names.index("addBusDeviceListener"), names.index("unavailable_device_ids"))
        self.assertLess(names.index("unavailable_device_ids"), names.index("replay_known_devices"))

    async def test_replayed_entities_are_available_and_unknown(self):
        await self.deliver(0x10, [schalter(1)])
        entity = self.platforms["switch"].entities[0]
        self.assertTrue(entity.available)
        self.assertIsNone(entity.is_on)

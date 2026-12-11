import asyncio
import unittest

from pyhausbus.BusHandler import BusHandler
from pyhausbus.HausBusCommand import HausBusCommand
from pyhausbus.SendQueue import PRIORITY_COMMAND, priority

from homeassistant.helpers.entity import Entity

from .helpers import FakeHass, FakePlatform, RecordingBusHandler, schalter


class HelpersTest(unittest.IsolatedAsyncioTestCase):
    def test_recording_bus_handler_reads_receiver_and_function(self):
        saved = BusHandler._singleInstance
        bus = BusHandler._singleInstance = RecordingBusHandler()
        self.addCleanup(setattr, BusHandler, "_singleInstance", saved)
        receiver = schalter(3).getObjectId()
        with priority(PRIORITY_COMMAND):
            HausBusCommand(receiver, 4, "toggle").send()
        self.assertEqual(bus.sent, [(receiver, 4, PRIORITY_COMMAND)])

    async def test_entity_stub_reads_attr_values(self):
        entity = Entity()
        entity._attr_unique_id, entity._attr_name, entity._attr_is_on = "u1", "n1", True
        self.assertEqual((entity.unique_id, entity.name, entity.is_on, entity.available),
                         ("u1", "n1", True, True))

    async def test_fake_platform_rejects_duplicate_unique_ids(self):
        hass = FakeHass()
        self.addCleanup(hass.config.cleanup)
        platform = FakePlatform("switch", hass)
        for _ in range(2):
            entity = Entity()
            entity._attr_unique_id = "u1"
            await platform(entity)
        self.assertEqual(len(platform.entities), 1)
        self.assertEqual(hass.duplicate_unique_ids, [("switch", "u1")])
        self.assertEqual(platform.entities[0].entity_id, "switch.u1")

    async def test_write_before_added_raises(self):
        with self.assertRaises(RuntimeError):
            Entity().async_write_ha_state()
        with self.assertRaises(RuntimeError):
            Entity().schedule_update_ha_state()

    async def _added_entity(self):
        hass = FakeHass()
        self.addCleanup(hass.config.cleanup)
        entity = Entity()
        entity._attr_unique_id = "u1"
        await FakePlatform("switch", hass)(entity)
        return hass, entity

    async def test_write_from_worker_thread_raises(self):
        hass, entity = await self._added_entity()
        with self.assertRaises(RuntimeError):
            await asyncio.to_thread(entity.async_write_ha_state)
        self.assertEqual(entity._writes, 0)

    async def test_call_soon_threadsafe_write_counts_once(self):
        hass, entity = await self._added_entity()
        await asyncio.to_thread(hass.loop.call_soon_threadsafe, entity.async_write_ha_state)
        await hass.drain()
        self.assertEqual(entity._writes, 1)

    async def test_schedule_update_defers_to_loop(self):
        hass, entity = await self._added_entity()
        await asyncio.to_thread(entity.schedule_update_ha_state)
        await hass.drain()
        self.assertEqual(entity._writes, 1)

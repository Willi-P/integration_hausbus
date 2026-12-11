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

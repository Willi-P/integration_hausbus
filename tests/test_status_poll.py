import asyncio
from unittest import mock

from homeassistant.exceptions import HomeAssistantError
from pyhausbus.HausBusUtils import getClassId
from pyhausbus.SendQueue import PRIORITY_STATUS
from pyhausbus.de.hausbus.homeassistant.proxy.schalter.data.Configuration import Configuration as SchalterConfiguration

from custom_components.hausbus.binary_sensor import HausbusBinarySensor
from custom_components.hausbus.cover import HausbusCover
from custom_components.hausbus.entity import HausbusEntity
from custom_components.hausbus.event import HausBusEvent
from custom_components.hausbus.light import HausbusLight
from custom_components.hausbus.number import HausbusControl
from custom_components.hausbus.sensor import HausbusSensor, HausbusRfidSensor, HausbusTemperaturSensor
from custom_components.hausbus.switch import HausbusSwitch

from .helpers import GatewayTestCase, dimmer, schalter, taster, temperatursensor


class StatusPollTest(GatewayTestCase):
    async def test_refreshed_polls_actuators_before_inputs_once_per_object(self):
        await self.deliver(0x10, [taster(1), schalter(2), temperatursensor(3), dimmer(4)])
        await asyncio.to_thread(self.gateway.deviceRefreshed, 0x10)
        sent = self.bus.sent
        # Schalter, Dimmer (getStatus=5), then Taster (getStatus=3); no sensor, no event
        self.assertEqual([(getClassId(oid), fn) for oid, fn, _ in sent], [(19, 5), (17, 5), (16, 3)])
        self.assertTrue(all(prio == PRIORITY_STATUS for _, _, prio in sent))

    async def test_broken_channel_does_not_stop_polling_others(self):
        await self.deliver(0x10, [schalter(1), schalter(2), dimmer(3)])
        broken, dup, other = self.platforms["switch"].entities[0], self.platforms["switch"].entities[1], \
            self.platforms["light"].entities[0]
        broken._channel = None
        dup._channel.getObjectId = mock.Mock(side_effect=RuntimeError("boom"))
        with self.assertLogs("custom_components.hausbus.gateway", level="ERROR"):
            await asyncio.to_thread(self.gateway.deviceRefreshed, 0x10)
        self.assertEqual([getClassId(oid) for oid, _, _ in self.bus.sent], [17])

    async def test_refreshed_after_close_sends_nothing(self):
        await self.deliver(0x10, [schalter(1)])
        self.gateway.close()
        await asyncio.to_thread(self.gateway.deviceRefreshed, 0x10)
        self.assertEqual(self.bus.sent, [])

    async def test_refreshed_unknown_device_sends_nothing(self):
        await asyncio.to_thread(self.gateway.deviceRefreshed, 0x99)
        self.assertEqual(self.bus.sent, [])

    async def test_get_hardware_status_sends_only_get_status(self):
        await self.deliver(0x10, [schalter(1)])
        entity = self.platforms["switch"].entities[0]
        await asyncio.to_thread(entity.get_hardware_status)
        self.assertEqual([fn for _, fn, _ in self.bus.sent], [5])

    async def _switch(self):
        await self.deliver(0x10, [schalter(1)])
        return self.platforms["switch"].entities[0]

    async def test_switch_set_configuration_waits_for_configuration(self):
        sw = await self._switch()
        sw.CONFIGURATION_TIMEOUT = 1.0
        config = SchalterConfiguration(1, 2, 3, None, 4)

        def get_configuration():
            self.hass.loop.call_soon(lambda: setattr(sw, "_configuration", config))
        sw._channel.getConfiguration = get_configuration
        sw._channel.setConfiguration = mock.Mock()
        await sw.async_switch_set_configuration(10, 20, 30)
        sw._channel.setConfiguration.assert_called_once_with(10, 20, 30, None, 4)

    async def test_switch_set_configuration_raises_after_timeout(self):
        sw = await self._switch()
        sw.CONFIGURATION_TIMEOUT = 0.05
        sw._channel.getConfiguration = mock.Mock()
        sw._channel.setConfiguration = mock.Mock()
        with self.assertLogs("custom_components.hausbus.entity", "WARNING"):
            with self.assertRaises(HomeAssistantError):
                await sw.async_switch_set_configuration(10, 20, 30)
        sw._channel.setConfiguration.assert_not_called()

    async def test_poll_flags(self):
        self.assertFalse(HausbusEntity.poll_on_refresh)
        for cls in (HausbusSwitch, HausbusLight, HausbusCover, HausbusControl, HausbusBinarySensor):
            self.assertTrue(cls.poll_on_refresh, cls)
        for cls in (HausbusSensor, HausbusTemperaturSensor, HausbusRfidSensor, HausBusEvent):
            self.assertFalse(cls.poll_on_refresh, cls)
        self.assertEqual(HausbusEntity.CONFIGURATION_TIMEOUT, 5.0)

"""Representation of a Haus-Bus gateway."""

from __future__ import annotations
import logging
import asyncio
import concurrent.futures
import threading
from collections.abc import Callable, Coroutine
from typing import Any, cast
from homeassistant.helpers.device_registry import async_get as async_get_device_registry
from pyhausbus.ABusFeature import ABusFeature
from pyhausbus.BusDataMessage import BusDataMessage
from pyhausbus.de.hausbus.homeassistant.proxy.Controller import Controller, EIndex
from pyhausbus.de.hausbus.homeassistant.proxy.controller.data.Configuration import Configuration
from pyhausbus.Templates import Templates
from pyhausbus.de.hausbus.homeassistant.proxy.controller.data.ModuleId import ModuleId
from pyhausbus.de.hausbus.homeassistant.proxy.controller.data.RemoteObjects import RemoteObjects

import re
from pyhausbus.HausBusUtils import HOMESERVER_DEVICE_ID
from pyhausbus.HomeServer import HomeServer
from pyhausbus.IBusDataListener import IBusDataListener
from pyhausbus.ObjectId import ObjectId
from pyhausbus.SendQueue import PRIORITY_STATUS, priority

from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.components.cover import DOMAIN as COVER_DOMAIN
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .device import HausbusDevice
from .entity import HausbusEntity
from .light import (Dimmer, HausbusDimmerLight, HausbusLedLight, HausbusBackLight, HausbusRGBDimmerLight, Led, LogicalButton, RGBDimmer)
from .switch import HausbusSwitch, Schalter
from .cover import HausbusCover, Rollladen
# from .number import HausBusNumber
from .sensor import HausbusTemperaturSensor, Temperatursensor, HausbusBrightnessSensor, Helligkeitssensor, HausbusHumiditySensor, Feuchtesensor, HausbusAnalogEingang, AnalogEingang
from .binary_sensor import HausbusBinarySensor
from .event import HausBusEvent
from .button import HausbusButton

from pyhausbus.de.hausbus.homeassistant.proxy.taster.data.EvCovered import EvCovered
from pyhausbus.de.hausbus.homeassistant.proxy.taster.data.EvFree import EvFree
from pyhausbus.de.hausbus.homeassistant.proxy.taster.data.EvHoldStart import EvHoldStart
from pyhausbus.de.hausbus.homeassistant.proxy.taster.data.EvHoldEnd import EvHoldEnd
from pyhausbus.de.hausbus.homeassistant.proxy.taster.data.EvClicked import EvClicked
from pyhausbus.de.hausbus.homeassistant.proxy.taster.data.EvDoubleClick import EvDoubleClick
from pyhausbus.de.hausbus.homeassistant.proxy.Taster import Taster
from pyhausbus.de.hausbus.homeassistant.proxy.PowerMeter import PowerMeter
from pyhausbus.de.hausbus.homeassistant.proxy.rFIDReader.data.EvData import EvData as RfidEvData

from .sensor import HausbusPowerMeter, \
  HausbusRfidSensor
from pyhausbus.de.hausbus.homeassistant.proxy import ProxyFactory, \
  temperatursensor
from .number import HausbusControl
from pyhausbus.de.hausbus.homeassistant.proxy.RFIDReader import RFIDReader

DOMAIN = "hausbus"

LOGGER = logging.getLogger(__name__)

# key of the event entity in registered_channels (its platform callback is registered as "EVENTS")
EVENT_DOMAIN = "event"
# seconds newDeviceDetected waits for the entity creation on the event loop
DELIVERY_TIMEOUT = 30.0


class HausbusGateway(IBusDataListener):  # type: ignore[misc]
    """Manages a Haus-Bus gateway."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry, home_server: HomeServer) -> None:
        """Initialize the system. Registers no listener (see start)."""
        self.hass = hass
        self.config_entry = config_entry
        self.devices: dict[str, HausbusDevice] = {}
        self.channels: dict[str, dict[tuple[str, str], HausbusEntity]] = {}
        self.events: dict[int, HausBusEvent] = {}
        self.home_server = home_server
        # set at the start of the unload; deliveries are ignored from then on
        self.closed: bool = False
        self._new_channel_listeners: dict[
            str, Callable[[HausbusEntity], Coroutine[Any, Any, None]]
        ] = {}
        # entities created so far, keyed by (object_id, domain); an entry is only made after the
        # platform callback returned, so a failed delivery creates the entity again later
        self.registered_channels: dict[tuple[int, str], HausbusEntity] = {}
        # serializes newDeviceDetected (never taken on the event loop, see close)
        self._delivery_lock = threading.Lock()
        # devices reported unavailable (all refresh attempts exhausted); initialised from the
        # library in start() (the refresher reports each change only once, so a reloaded
        # gateway re-reads it); changed by deviceAvailabilityChanged and start() under the lock
        self._unavailable_devices: set[int] = set()
        self._availability_lock = threading.Lock()

        # Listener für state_changed registrieren
        # self.hass.bus.async_listen("state_changed", self._state_changed_listener)

        # asyncio.run_coroutine_threadsafe(self.async_delete_devices(), self.hass.loop)

    def createDiscoveryButton(self) -> None:
      """Creates a Button to manually start device discovery (no automatic discovery)."""

      async def discovery_callback():
        LOGGER.debug("Search devices")
        await self.hass.async_add_executor_job(self.home_server.searchDevices)

      button = HausbusButton("hausbus_discovery_button", "Discover Haus-Bus Devices", discovery_callback)
      self.hass.async_create_task(self._new_channel_listeners[BUTTON_DOMAIN](button))

    def start(self, allowed_ids: set[int] | None, refresh_ids: list[int]) -> None:
      """Register as listener (after all platforms registered their callbacks), replay the
      cache and refresh the registry devices. allowed_ids None: no cache filter."""
      try:
        self.home_server.addBusEventListener(self)
        self.home_server.addBusDeviceListener(self)
        # after the registration: reports from now on reach this listener, earlier ones are in
        # the library state; the lock keeps a concurrent report from being overwritten by the read
        with self._availability_lock:
          self._unavailable_devices = set(self.home_server.unavailable_device_ids())
        # always after addBusDeviceListener: a listener removed and re-added needs a new replay
        self.home_server.replay_known_devices(self, allowed_ids)
        self.home_server.refresh_devices(refresh_ids)
      except Exception:
        # no listener may stay registered on a failed setup
        self.close()
        raise

    def close(self) -> None:
      """Stop receiving deliveries and bus events (unload). Runs on the event loop and must not
      take _delivery_lock: newDeviceDetected holds it while waiting for the loop."""
      self.closed = True
      self.home_server.removeBusEventListener(self)
      self.home_server.removeBusDeviceListener(self)

    def add_device(self, device_id: str, module: ModuleId) -> None:
        """Add a new Haus-Bus Device to this gateway's device list."""
        if device_id not in self.devices:
            self.devices[device_id] = HausbusDevice(device_id, module.getFirmwareId().getTemplateId() + " " + str(module.getMajorRelease()) + "." + str(module.getMinorRelease()), module.getName(), module.getFirmwareId())
        else:
            self.devices[device_id].update_module(module)

        if device_id not in self.channels:
            self.channels[device_id] = {}

    def get_device(self, object_id: ObjectId) -> HausbusDevice | None:
        """Get the device referenced by ObjectId from the devices list."""
        return self.devices.get(str(object_id.getDeviceId()))

    def get_event_entity(self, object_id: int) -> HausBusEvent | None:
        """Get the event referenced by ObjectId."""
        return self.events.get(object_id)

    def get_channel_list(self, object_id: ObjectId) -> dict[tuple[str, str], HausbusEntity] | None:
        """Get the channel list of a device referenced by ObjectId."""
        return self.channels.get(str(object_id.getDeviceId()))

    def get_channel_id(self, object_id: ObjectId) -> tuple[str, str]:
        """Get the channel identifier from an ObjectId."""
        return (str(object_id.getClassId()), str(object_id.getInstanceId()))

    def get_channel(self, object_id: ObjectId) -> HausbusEntity | None:
        """Get channel for to a ObjectId."""
        channels = self.get_channel_list(object_id)
        if channels is not None:
            channel_id = self.get_channel_id(object_id)
            return channels.get(channel_id)
        return None

    def plan_entities(self, channel: ABusFeature, device: HausbusDevice
                      ) -> list[tuple[tuple[int, str], Callable[[], HausbusEntity]]]:
        """Entities for a channel as ((object_id, domain), factory) without creating them."""
        object_id = channel.getObjectId()

        # Specials
        if device.is_leistungs_regler() and isinstance(channel, Schalter) and "Rote Modul LED" not in channel.getName():
          factory, domain = HausbusControl, NUMBER_DOMAIN
        # LIGHT
        elif isinstance(channel, Dimmer):
          factory, domain = HausbusDimmerLight, LIGHT_DOMAIN
        elif isinstance(channel, Led):
          factory, domain = HausbusLedLight, LIGHT_DOMAIN
        elif isinstance(channel, LogicalButton):
          factory, domain = HausbusBackLight, LIGHT_DOMAIN
        elif isinstance(channel, RGBDimmer):
          factory, domain = HausbusRGBDimmerLight, LIGHT_DOMAIN
        # SWITCH
        elif isinstance(channel, Schalter):
          factory, domain = HausbusSwitch, SWITCH_DOMAIN
        # COVER
        elif isinstance(channel, Rollladen):
          factory, domain = HausbusCover, COVER_DOMAIN
        # SENSOR
        elif isinstance(channel, Temperatursensor):
          factory, domain = HausbusTemperaturSensor, SENSOR_DOMAIN
        elif isinstance(channel, Helligkeitssensor):
          factory, domain = HausbusBrightnessSensor, SENSOR_DOMAIN
        elif isinstance(channel, Feuchtesensor):
          factory, domain = HausbusHumiditySensor, SENSOR_DOMAIN
        elif isinstance(channel, AnalogEingang):
          factory, domain = HausbusAnalogEingang, SENSOR_DOMAIN
        elif isinstance(channel, PowerMeter):
          factory, domain = HausbusPowerMeter, SENSOR_DOMAIN
        elif isinstance(channel, RFIDReader):
          factory, domain = HausbusRfidSensor, SENSOR_DOMAIN
        elif isinstance(channel, Taster):
          factory, domain = HausbusBinarySensor, BINARY_SENSOR_DOMAIN
        else:
          LOGGER.debug("no entity created for %s", channel)
          return []

        planned = [((object_id, domain), lambda: factory(channel, device))]
        # additional event entity for all binary inputs and pushbuttons
        if isinstance(channel, Taster):
          planned.append(((object_id, EVENT_DOMAIN), lambda: HausBusEvent(channel, device)))
        return planned

    def newDeviceDetected(
        self,
        device_id: int,
        model_type: str,
        module_id: ModuleId,
        configuration: Configuration,
        channels: list[ABusFeature],
    ) -> bool:
        """Handle a discovered Haus-Bus device (refresher thread). Idempotent and serialized;
        False means not delivered (closed or timeout); the library offers the device again on the next refresh or listener registration."""

        if self.closed:
            return False

        with self._delivery_lock:
            if self.closed:
                return False

            LOGGER.debug(
                "newDeviceDetected: device_id %s model_type %s module_id %s configuration %s channels %s",
                device_id,
                model_type,
                module_id,
                configuration,
                channels,
            )

            # update_module before set_config: the module name depends on the firmware id
            self.add_device(str(device_id), module_id)
            device = self.devices[str(device_id)]
            device.set_config(configuration)

            if device.is_leistungs_regler():
                model_type = "SSR Leistungsregler"
            elif device.is_rollo_modul():
                nr_schalter = sum(1 for instance in channels if isinstance(instance, Schalter))
                if nr_schalter > 6:
                    model_type="8-fach Rollos"
                else:
                    model_type="2-fach Rollos"

            device.set_model_id(model_type)

            planned = [entry for channel in channels for entry in self.plan_entities(channel, device)]

            future = asyncio.run_coroutine_threadsafe(
                self._async_apply_device(device_id, device, planned), self.hass.loop)
            try:
                return future.result(timeout=DELIVERY_TIMEOUT)
            except concurrent.futures.TimeoutError:
                LOGGER.warning("delivery of device %s timed out", device_id)
                future.cancel()
                return False

    async def _async_apply_device(
        self, device_id: int, device: HausbusDevice,
        planned: list[tuple[tuple[int, str], Callable[[], HausbusEntity]]],
    ) -> bool:
        """Create the device and its missing entities (event loop)."""
        if self.closed:
            return False

        await self.async_register_device(device_id, device)

        # computed once: a report arriving during the awaits below updates the entities that
        # already exist; one created later from this stale value is corrected by the next report
        available = device_id not in self._unavailable_devices
        self._retire_stale_entities(device_id, {key for key, _ in planned})

        # Inputs merken für die Trigger (alle Taster, auch bereits angelegte)
        inputs = []

        for key, factory in planned:
            if self.closed:
                return False
            object_id, domain = key
            entity = self.registered_channels.get(key)
            rehook = False
            if entity is None:
                entity = factory()
                LOGGER.debug(f"new channel {entity.__class__.__name__} for {object_id}")
                entity._attr_available = available
                await self._new_channel_listeners["EVENTS" if domain == EVENT_DOMAIN else domain](entity)
                self.registered_channels[key] = entity
            else:
                LOGGER.debug(f"already registered {key}")
                rehook = not self._is_active(key, entity)

            if domain == EVENT_DOMAIN:
                self.events[object_id] = entity
                inputs.append(entity._channel.getName())
            else:
                self.channels.setdefault(str(device_id), {})[self.get_channel_id(ObjectId(object_id))] = entity
            if rehook:
                # a channel that returned: same entity, available again
                entity._attr_available = available
                if entity.hass is not None:
                    entity.async_write_ha_state()

        if inputs:
            self.hass.data.setdefault(DOMAIN, {})
            self.hass.data[DOMAIN][device.hass_device_entry_id] = {"inputs": inputs}
            LOGGER.debug(f"{inputs} inputs angemeldet {device.hass_device_entry_id} deviceId {device_id}")
        return True


    def _is_active(self, key: tuple[int, str], entity: HausbusEntity) -> bool:
        """True if the entity currently receives the events of its channel."""
        object_id, domain = key
        if domain == EVENT_DOMAIN:
            return self.events.get(object_id) is entity
        channels = self.channels.get(str(ObjectId(object_id).getDeviceId()), {})
        return channels.get(self.get_channel_id(ObjectId(object_id))) is entity

    def _retire_stale_entities(self, device_id: int, planned_keys: set[tuple[int, str]]) -> None:
        """Entities of this device that are no longer planned (channel dropped or domain
        replaced) get no events any more and become unavailable; never deleted (event loop)."""
        for key, entity in list(self.registered_channels.items()):
            object_id, domain = key
            if key in planned_keys or ObjectId(object_id).getDeviceId() != device_id:
                continue
            if not self._is_active(key, entity):
                continue
            if domain == EVENT_DOMAIN:
                del self.events[object_id]
            else:
                del self.channels[str(device_id)][self.get_channel_id(ObjectId(object_id))]
            entity._attr_available = False
            if entity.hass is not None:
                entity.async_write_ha_state()
            new_domains = sorted(d for o, d in planned_keys if o == object_id)
            outcome = f"replaced by {','.join(new_domains)}" if new_domains else "dropped"
            LOGGER.info("device %s: entity %s (%s) %s, the old entity is unavailable",
                        device_id, object_id, domain, outcome)

    def deviceAvailabilityChanged(self, device_id: int, available: bool) -> None:
        """Mark all active entities of the device (refresher thread)."""
        with self._availability_lock:
            if available:
                self._unavailable_devices.discard(device_id)
            else:
                self._unavailable_devices.add(device_id)
        if self.closed:
            return
        entities = list(self.channels.get(str(device_id), {}).values())
        entities += [e for oid, e in list(self.events.items())
                     if ObjectId(oid).getDeviceId() == device_id]
        for entity in entities:
            entity._attr_available = available
            if entity.hass is not None:
                self.hass.loop.call_soon_threadsafe(entity.async_write_ha_state)

    def deviceRefreshed(self, device_id: int) -> None:
        """Query the status of the polled entities after a refresh (refresher thread):
        actuators before inputs, one query per object, lowest priority."""
        if self.closed:
            return
        entities = list(self.channels.get(str(device_id), {}).values())
        entities = [e for e in entities if type(e).poll_on_refresh]
        # stable: actuators first, inputs (binary sensors) after, each in channel order
        entities.sort(key=lambda e: isinstance(e, HausbusBinarySensor))
        queried: set[int] = set()
        with priority(PRIORITY_STATUS):
            for entity in entities:
                try:
                    if entity._channel is None:
                        continue
                    object_id = entity._channel.getObjectId()
                    if object_id in queried:
                        continue
                    queried.add(object_id)
                    entity.get_hardware_status()
                except Exception:
                    LOGGER.exception("status query of %s failed", entity)

    def busDataReceived(self, busDataMessage: BusDataMessage) -> None:
        """Handle Haus-Bus messages."""

        object_id = ObjectId(busDataMessage.getSenderObjectId())
        data = busDataMessage.getData()
        device_id = object_id.getDeviceId()
        device = self.get_device(object_id)
        
        # ignore messages from own server
        if self.home_server.is_internal_device(device_id):
            return


        LOGGER.debug(f"busDataReceived with data = {data} from {object_id}")

        # Device_trigger und Events melden
        eventEntity = self.get_event_entity(object_id.getValue())
        if eventEntity is not None:
          LOGGER.debug(f"eventEntity is {eventEntity}")
          eventEntity.handle_event(data)
          self.generate_device_trigger(data, device, object_id)

        # Alles andere wird an die jeweiligen Channel weitergeleitet
        channel = self.get_channel(object_id)

        # all channel events
        if isinstance(channel, HausbusEntity):
          LOGGER.debug(f" handle_event {channel} {data}")
          channel.handle_event(data)

        if isinstance(channel, HausbusRfidSensor) and isinstance(data, RfidEvData):
          LOGGER.debug(f" rfid data {channel} {data}")
          self.hass.loop.call_soon_threadsafe(lambda: self.hass.bus.async_fire("hausbus_rfid_event", {"device_id": device.hass_device_entry_id, "tag": data.getTagID()}))

        else:
          LOGGER.debug(f"kein zugehöriger channel")


    def generate_device_trigger(self, data, device: HausbusDevice, object_id: ObjectId):

        eventType = {
              EvCovered: "button_pressed",
              EvFree: "button_released",
              EvHoldStart: "button_hold_start",
              EvHoldEnd: "button_hold_end",
              EvClicked: "button_clicked",
              EvDoubleClick: "button_double_clicked",
            }.get(type(data), "unknown")

        if eventType != "unknown":
          name = Templates.get_instance().get_feature_name_from_template(device.firmware_id, device.fcke, object_id.getClassId(), object_id.getInstanceId())
          if name is not None:
            LOGGER.debug(f"sending trigger {eventType} name {name} hass_device_id {device.hass_device_entry_id}")
            self.hass.loop.call_soon_threadsafe(lambda: self.hass.bus.async_fire("hausbus_button_event", {"device_id": device.hass_device_entry_id, "type": eventType, "subtype": name}))
          else:
            LOGGER.debug(f"unknown name for event {data}")

    def register_platform_add_channel_callback(self, add_channel_callback: Callable[[HausbusEntity], Coroutine[Any, Any, None]], platform: str,) -> None:
        """Register add channel callbacks."""
        self._new_channel_listeners[platform] = add_channel_callback

    def extract_final_number(self, text: str) -> int | None:
      match = re.search(r"(\d+)$", text.strip())
      if match:
        return int(match.group(1))
      return None

    async def removeDevice(self, device_id: str) -> bool:
      """Forget the device in the library (executor) and drop all its gateway state (event loop).
      True also for an unknown device, False for a non-numeric id."""
      LOGGER.debug(f"delete device {device_id}")
      try:
        number = int(device_id)
      except (TypeError, ValueError):
        LOGGER.warning("cannot remove device with identifier %r", device_id)
        return False

      # first: the library stops refreshing and caching it, then the gateway state goes
      await self.hass.async_add_executor_job(self.home_server.forget_device, number)

      key = str(number)
      device = self.devices.pop(key, None)
      self.channels.pop(key, None)
      # collected first, never deleted while iterating
      for object_id in [o for o in self.events if ObjectId(o).getDeviceId() == number]:
        del self.events[object_id]
      for registered in [k for k in self.registered_channels if ObjectId(k[0]).getDeviceId() == number]:
        del self.registered_channels[registered]
      with self._availability_lock:
        self._unavailable_devices.discard(number)
      if device is not None:
        self.hass.data.get(DOMAIN, {}).pop(device.hass_device_entry_id, None)
      return True

    def resetDevice(self, device_id:str):
      LOGGER.debug(f"reset device {device_id}")

      for objectIdStr, hausBusDevice in self.devices.items():
        if hausBusDevice.hass_device_entry_id == device_id:
          device_id_int = int(hausBusDevice.device_id)
          LOGGER.debug(f"resetting device {device_id_int}")
          Controller.create(device_id_int, 1).reset()
          return True
        else:
          LOGGER.debug(f"passt nicht {hausBusDevice.hass_device_entry_id}")
      return False

    async def async_register_device(self, device_id: int, hausBusDevice: HausbusDevice):
        """Creates or updates the device in the hass registry."""

        device_registry = dr.async_get(self.hass)

        device_entry = device_registry.async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            identifiers={(DOMAIN, str(device_id))},
            manufacturer=hausBusDevice.manufacturer,
            model=hausBusDevice.model_id,
            name=hausBusDevice.name,
            sw_version=hausBusDevice.software_version,
            hw_version=hausBusDevice.hardware_version,
        )
        device_entry = device_registry.async_update_device(
            device_entry.id,
            model=hausBusDevice.model_id,
            sw_version=hausBusDevice.software_version,
            hw_version=hausBusDevice.hardware_version,
        ) or device_entry

        LOGGER.debug(
            "register_device: hassEntryId = %s, device_id = %s, model = %s, name = %s, sw_version = %s",
            device_entry.id,
            str(device_id),
            hausBusDevice.model_id,
            hausBusDevice.name,
            hausBusDevice.software_version,
        )

        hausBusDevice.set_hass_device_entry_id(device_entry.id)

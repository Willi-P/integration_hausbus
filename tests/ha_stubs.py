"""Minimal stand-ins for the Home Assistant / voluptuous modules the integration imports.

install() always replaces the real modules (even when installed) so tests are deterministic.
Extend the stubs here when an import fails; never adapt production code to the stubs.
"""
from __future__ import annotations

import enum
import sys
import threading
import types
from typing import Any


def _mod(name: str, **attrs: Any) -> types.ModuleType:
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    parent, _, child = name.rpartition(".")
    if parent:
        setattr(sys.modules[parent], child, module)
    return module


def _attr_property(attr: str, default: Any = None) -> property:
    return property(lambda self: getattr(self, "_attr_" + attr, default))


def _install_core() -> None:
    class HomeAssistant:
        pass

    class ServiceCall:
        def __init__(self, data: dict | None = None) -> None:
            self.data = data or {}

    _mod("homeassistant")
    _mod("homeassistant.core", HomeAssistant=HomeAssistant, ServiceCall=ServiceCall,
         CALLBACK_TYPE=Any, callback=lambda func: func)

    class Platform(str, enum.Enum):
        LIGHT = "light"
        SWITCH = "switch"
        BINARY_SENSOR = "binary_sensor"
        SENSOR = "sensor"
        EVENT = "event"
        COVER = "cover"
        BUTTON = "button"
        NUMBER = "number"

        def __str__(self) -> str:
            return self.value

    class UnitOfTemperature(str, enum.Enum):
        CELSIUS = "°C"
        FAHRENHEIT = "°F"

    class UnitOfPower(str, enum.Enum):
        WATT = "W"
        KILO_WATT = "kW"

    _mod("homeassistant.const", CONF_HOST="host", Platform=Platform, LIGHT_LUX="lx",
         PERCENTAGE="%", UnitOfTemperature=UnitOfTemperature, UnitOfPower=UnitOfPower)

    class HomeAssistantError(Exception):
        pass

    class ConfigEntryNotReady(HomeAssistantError):
        pass

    _mod("homeassistant.exceptions", HomeAssistantError=HomeAssistantError,
         ConfigEntryNotReady=ConfigEntryNotReady)

    class ConfigEntry:
        def __init__(self, data: dict | None = None, entry_id: str = "entry1", **kwargs: Any) -> None:
            self.data = data or {}
            self.entry_id = entry_id
            self.runtime_data = None
            self.options = {}
            for key, value in kwargs.items():
                setattr(self, key, value)

        def __class_getitem__(cls, item: Any) -> type:
            return cls

    class ConfigFlow:
        domain: str | None = None

        def __init_subclass__(cls, domain: str | None = None, **kwargs: Any) -> None:
            super().__init_subclass__(**kwargs)
            cls.domain = domain

        def async_show_form(self, **kwargs: Any) -> dict:
            return {"type": "form", **kwargs}

        def async_show_progress(self, **kwargs: Any) -> dict:
            return {"type": "progress", **kwargs}

        def async_show_progress_done(self, **kwargs: Any) -> dict:
            return {"type": "progress_done", **kwargs}

        def async_create_entry(self, **kwargs: Any) -> dict:
            return {"type": "create_entry", **kwargs}

    _mod("homeassistant.config_entries", ConfigEntry=ConfigEntry, ConfigFlow=ConfigFlow,
         SOURCE_USER="user")
    _mod("homeassistant.data_entry_flow", FlowResult=dict)


def _install_helpers() -> None:
    _mod("homeassistant.helpers")
    _mod("homeassistant.helpers.config_validation", string=str, entity_id=str)

    class Entity:
        hass = None
        entity_id = None
        platform = None
        _attr_available = True
        _attr_unique_id = None
        _attr_name = None
        _attr_device_info = None
        _attr_has_entity_name = False
        _attr_extra_state_attributes = None
        _attr_device_class = None
        _attr_icon = None
        _attr_translation_key = None
        _attr_is_on = None
        _writes = 0

        unique_id = _attr_property("unique_id")
        name = _attr_property("name")
        device_info = _attr_property("device_info")
        has_entity_name = _attr_property("has_entity_name", False)
        extra_state_attributes = _attr_property("extra_state_attributes")
        device_class = _attr_property("device_class")
        icon = _attr_property("icon")
        translation_key = _attr_property("translation_key")
        is_on = _attr_property("is_on")

        @property
        def available(self) -> bool:
            return self._attr_available

        def _require_hass(self) -> None:
            if self.hass is None:
                raise RuntimeError(
                    f"Attribute hass is None for {self!r}: entity was not added to Home Assistant")

        def async_write_ha_state(self) -> None:
            self._require_hass()
            loop_thread = getattr(self.hass, "loop_thread_id", None)
            if loop_thread is not None and threading.get_ident() != loop_thread:
                raise RuntimeError("async_write_ha_state called from a thread other than the event loop")
            self._writes += 1

        def schedule_update_ha_state(self, force_refresh: bool = False) -> None:
            self._require_hass()
            self.hass.loop.call_soon_threadsafe(self.async_write_ha_state)

        async def async_added_to_hass(self) -> None:
            pass

        async def async_will_remove_from_hass(self) -> None:
            pass

    _mod("homeassistant.helpers.entity", Entity=Entity)

    class _Platform:
        def async_register_entity_service(self, *args: Any, **kwargs: Any) -> None:
            pass

    _platform = _Platform()
    _mod("homeassistant.helpers.entity_platform", AddEntitiesCallback=Any,
         async_get_current_platform=lambda: _platform)

    class DeviceEntry:
        def __init__(self, id: str, **kwargs: Any) -> None:
            self.id = id
            self.identifiers = kwargs.get("identifiers", set())
            self.config_entries = kwargs.get("config_entries", set())
            for key, value in kwargs.items():
                setattr(self, key, value)

    class DeviceRegistry:
        pass

    _mod("homeassistant.helpers.device_registry", DeviceInfo=dict, DeviceEntry=DeviceEntry,
         DeviceRegistry=DeviceRegistry, async_get=lambda hass: hass.device_registry,
         async_entries_for_config_entry=lambda registry, entry_id: [
             d for d in registry.devices.values() if entry_id in d.config_entries])

    class _EntityRegistry:
        def __init__(self) -> None:
            self.updated: list[Any] = []
            self.removed: list[Any] = []

        def async_update_entity_options(self, entity_id: Any, *args: Any, **kwargs: Any) -> None:
            self.updated.append(entity_id)

        def async_remove(self, entity_id: Any) -> None:
            self.removed.append(entity_id)

    _entity_registry = _EntityRegistry()
    _mod("homeassistant.helpers.entity_registry", async_get=lambda hass: _entity_registry,
         EntityRegistry=_EntityRegistry)
    _mod("homeassistant.helpers.typing", ConfigType=dict)


def _install_components() -> None:
    _mod("homeassistant.components")

    def comp(domain: str, **attrs: Any) -> None:
        _mod("homeassistant.components." + domain, DOMAIN=domain, **attrs)

    def entity_class(name: str) -> type:
        base = sys.modules["homeassistant.helpers.entity"].Entity
        return type(name, (base,), {})

    class ColorMode(str, enum.Enum):
        UNKNOWN = "unknown"
        ONOFF = "onoff"
        BRIGHTNESS = "brightness"
        HS = "hs"

    class CoverEntityFeature(enum.IntFlag):
        OPEN = 1
        CLOSE = 2
        SET_POSITION = 4
        STOP = 8

    class CoverDeviceClass(str, enum.Enum):
        BLIND = "blind"
        SHUTTER = "shutter"

    class SensorDeviceClass(str, enum.Enum):
        TEMPERATURE = "temperature"
        HUMIDITY = "humidity"
        ILLUMINANCE = "illuminance"
        POWER = "power"

    class SensorStateClass(str, enum.Enum):
        MEASUREMENT = "measurement"

    comp("light", LightEntity=entity_class("LightEntity"), ColorMode=ColorMode,
         ATTR_BRIGHTNESS="brightness", ATTR_BRIGHTNESS_PCT="brightness_pct", ATTR_HS_COLOR="hs_color")
    comp("switch", SwitchEntity=entity_class("SwitchEntity"))
    comp("cover", CoverEntity=entity_class("CoverEntity"), CoverEntityFeature=CoverEntityFeature,
         CoverDeviceClass=CoverDeviceClass)
    comp("button", ButtonEntity=entity_class("ButtonEntity"))
    comp("sensor", SensorEntity=entity_class("SensorEntity"), SensorDeviceClass=SensorDeviceClass,
         SensorStateClass=SensorStateClass)
    comp("number", NumberEntity=entity_class("NumberEntity"))
    comp("binary_sensor", BinarySensorEntity=entity_class("BinarySensorEntity"))
    comp("event", EventEntity=entity_class("EventEntity"))

    class _Schema:
        def extend(self, *args: Any, **kwargs: Any) -> "_Schema":
            return self

    _mod("homeassistant.components.device_automation")
    _mod("homeassistant.components.device_automation.trigger", DEVICE_TRIGGER_BASE_SCHEMA=_Schema())


def _install_voluptuous() -> None:
    class _Marker:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.args = args

        def __call__(self, value: Any = None) -> Any:
            return value

    class Invalid(Exception):
        pass

    _mod("voluptuous", Schema=_Marker, Optional=_Marker, Required=_Marker, All=_Marker,
         Coerce=_Marker, Range=_Marker, In=_Marker, Any=_Marker, Boolean=_Marker,
         Invalid=Invalid, ALLOW_EXTRA=1)


def install() -> None:
    for name in [n for n in sys.modules if n == "homeassistant" or n.startswith("homeassistant.")
                 or n == "voluptuous" or n.startswith("voluptuous.")]:
        del sys.modules[name]
    _install_core()
    _install_helpers()
    _install_components()
    _install_voluptuous()

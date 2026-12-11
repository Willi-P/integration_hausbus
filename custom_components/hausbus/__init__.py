"""Integration for all haus-bus.de modules"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from typing import TypeAlias

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import config_validation as cv

from .gateway import HausbusGateway
from .const import CACHE_FILE_NAME, DATA_BROADCAST_IP, DOMAIN
from .server import build_home_server, registry_device_ids, shutdown_and_delete_cache

PLATFORMS: list[Platform] = [Platform.LIGHT, Platform.SWITCH, Platform.BINARY_SENSOR, Platform.SENSOR, Platform.EVENT, Platform.COVER, Platform.BUTTON, Platform.NUMBER]

LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema(
            {
                vol.Optional(CONF_HOST): cv.string,
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)


@dataclass
class HausbusConfig:
    """Class for Hausbus ConfigEntry."""

    gateway: HausbusGateway


HausbusConfigEntry: TypeAlias = ConfigEntry[HausbusConfig]


async def async_setup_entry(hass: HomeAssistant, entry: HausbusConfigEntry) -> bool:
    """Set up Haus-Bus integration from a config entry."""

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN]["entity_info"] = {}

    # every attempt sets the fixed broadcast address again (BusHandler.shutdown drops it)
    try:
        home_server = await hass.async_add_executor_job(
            build_home_server, hass.data[DOMAIN].get(DATA_BROADCAST_IP))
    except (TimeoutError, OSError) as err:
        raise ConfigEntryNotReady(f"Cannot open the Haus-Bus UDP connection: {err}") from err

    await hass.async_add_executor_job(home_server.load_cache, hass.config.path(CACHE_FILE_NAME))

    gateway = HausbusGateway(hass, entry, home_server)
    entry.runtime_data = HausbusConfig(gateway)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # button to manually start device discovery (no discovery on start)
    gateway.createDiscoveryButton()

    ids = registry_device_ids(hass, entry)
    # empty registry (first install): no cache filter (set() would discard every file entry)
    gateway.start(ids or None, sorted(ids))

    return True


def _loaded_gateway(hass: HomeAssistant) -> HausbusGateway:
    """The gateway of a loaded entry; the services stay registered after an unload."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        runtime_data = getattr(entry, "runtime_data", None)
        if runtime_data is not None and not runtime_data.gateway.closed:
            return runtime_data.gateway
    raise HomeAssistantError("No Hausbus-Gateway available")


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the Haus-Bus integration (global services etc.)."""

    domain_config = config.get(DOMAIN, {})
    host = domain_config.get(CONF_HOST)
    hass.data.setdefault(DOMAIN, {})
    if host:
        LOGGER.debug("using direct bridge ip %s", host)
        # applied in every setup attempt (executor), never here in the event loop
        hass.data[DOMAIN][DATA_BROADCAST_IP] = host

    async def discover_devices(call: ServiceCall):
        LOGGER.debug("Search devices service called")
        gateway = _loaded_gateway(hass)
        await hass.async_add_executor_job(gateway.home_server.searchDevices)

    hass.services.async_register(DOMAIN, "discover_devices", discover_devices)

    async def reset_service(call):
        gateway = _loaded_gateway(hass)

        device_id = call.data.get("device_id")
        if not device_id or not isinstance(device_id, str):
            raise HomeAssistantError("device_id missing")

        LOGGER.debug("Reset device %s called", device_id)
        try:
            gateway.resetDevice(device_id)
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(f"Failed to reset device {device_id}: {err}") from err

    hass.services.async_register(DOMAIN, "reset_device", reset_service)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: HausbusConfigEntry) -> bool:
    """Unload a config entry. Services stay (registered in async_setup)."""
    gateway = entry.runtime_data.gateway

    # first: deliveries arriving from now on are ignored; never waits for the refresher
    gateway.close()

    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: HausbusConfigEntry) -> None:
    """Stop the HomeServer threads, then delete the device cache."""
    runtime_data = getattr(entry, "runtime_data", None)
    server = runtime_data.gateway.home_server if runtime_data is not None else None
    await hass.async_add_executor_job(
        shutdown_and_delete_cache, server, hass.config.path(CACHE_FILE_NAME))


async def async_remove_config_entry_device(hass, config_entry, device_entry):
    """Handle removal of a device from the integration."""

    runtime_data = getattr(config_entry, "runtime_data", None)
    if runtime_data is None:
        return False
    gateway = runtime_data.gateway

    identifiers = device_entry.identifiers
    for domain, device_id in identifiers:
        if domain == DOMAIN:
            return bool(await gateway.removeDevice(device_id))

    return False
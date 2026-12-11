"""Building and tearing down the pyhausbus HomeServer (blocking: executor only)."""

from __future__ import annotations

import logging
import os

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pyhausbus.BusHandler import BusHandler
from pyhausbus.HomeServer import HomeServer

from .const import DOMAIN

LOGGER = logging.getLogger(__name__)


def build_home_server(fixed_broadcast_ip: str | None) -> HomeServer:
    """Set the fixed broadcast address (if any), then build the HomeServer.

    Blocks (socket setup, thread start): only call in the executor. Called in every
    setup attempt, because BusHandler.shutdown drops the fixed address with the singleton.
    May raise OSError or TimeoutError.
    """
    if fixed_broadcast_ip:
        BusHandler.getInstance().setBroadcastIp(fixed_broadcast_ip)
    return HomeServer()


def shutdown_and_delete_cache(server: HomeServer | None, path: str) -> None:
    """Stop the HomeServer threads, then delete the cache file so it is not rewritten.

    server None: the current HomeServer singleton (if any). Blocks: executor only.
    """
    if server is None:
        server = HomeServer._instance
    if server is not None:
        try:
            server.shutdown()
        except Exception:
            LOGGER.warning("HomeServer shutdown failed, deleting the cache anyway", exc_info=True)
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def registry_device_ids(hass: HomeAssistant, entry: ConfigEntry) -> set[int]:
    """Haus-Bus device ids of all registry devices of this config entry."""
    registry = dr.async_get(hass)
    ids: set[int] = set()
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        for domain, identifier in device.identifiers:
            if domain != DOMAIN:
                continue
            try:
                ids.add(int(identifier))
            except (ValueError, TypeError):
                LOGGER.debug("ignoring device identifier %r", identifier)
    return ids

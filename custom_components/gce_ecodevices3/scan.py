"""Network search glue between Home Assistant and the discovery module."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
import logging

from homeassistant.components import network
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.util.hass_dict import HassKey

from . import discovery
from .discovery import DiscoveredDevice, EcoDevices3DiscoveryError

_LOGGER = logging.getLogger(__name__)

# Only one search at a time: they all need the same UDP port.
_LOCK: HassKey[asyncio.Lock] = HassKey("gce_ecodevices3_scan_lock")


async def async_scan(
    hass: HomeAssistant, targets: Iterable[str] | None = None
) -> list[DiscoveredDevice]:
    """Return the EcoDevices 3 found on the network, none when the search cannot run."""
    if targets is None:
        targets = [
            str(address) for address in await network.async_get_ipv4_broadcast_addresses(hass)
        ]
    lock = hass.data.setdefault(_LOCK, asyncio.Lock())
    async with lock:
        try:
            return await discovery.async_discover(targets)
        except EcoDevices3DiscoveryError as err:
            _LOGGER.debug("Network search skipped: %s", err)
            return []


async def async_update_address(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Look for the device of an entry and store its address if it changed."""
    for device in await async_scan(hass):
        if device.mac != entry.unique_id:
            continue
        if (device.host, device.port) == (entry.data[CONF_HOST], entry.data[CONF_PORT]):
            return False
        _LOGGER.info("The EcoDevices 3 %s moved to %s", entry.title, device.host)
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_HOST: device.host, CONF_PORT: device.port}
        )
        return True
    return False

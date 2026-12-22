"""The GCE EcoDevices 3 integration."""

from __future__ import annotations

from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac

from .api import (
    EcoDevices3AuthError,
    EcoDevices3Client,
    EcoDevices3ConnectionError,
    EcoDevices3ResponseError,
)
from .const import DOMAIN
from .coordinator import EcoDevices3ConfigEntry, EcoDevices3Coordinator
from .models import SystemInfo
from .scan import async_update_address

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.SWITCH]


class _WrongDeviceError(Exception):
    """Another device answers at the configured address."""


async def _async_connect(
    hass: HomeAssistant, entry: EcoDevices3ConfigEntry
) -> tuple[EcoDevices3Client, SystemInfo]:
    """Reach the device of an entry at its stored address and check it is the right one."""
    client = EcoDevices3Client(
        async_get_clientsession(hass),
        entry.data[CONF_HOST],
        entry.data[CONF_API_KEY],
        port=entry.data[CONF_PORT],
    )
    system_info = await client.async_get_system_info()
    if format_mac(system_info.mac) != entry.unique_id:
        raise _WrongDeviceError
    return client, system_info


async def async_setup_entry(hass: HomeAssistant, entry: EcoDevices3ConfigEntry) -> None:
    """Set up an EcoDevices 3 from a config entry."""
    try:
        try:
            client, system_info = await _async_connect(hass, entry)
        except EcoDevices3ConnectionError, _WrongDeviceError:
            # The device may have changed address: look for it on the network.
            if not await async_update_address(hass, entry):
                raise
            client, system_info = await _async_connect(hass, entry)
    except EcoDevices3AuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except EcoDevices3ConnectionError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from err
    except EcoDevices3ResponseError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="invalid_response"
        ) from err
    except _WrongDeviceError as err:
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="wrong_device") from err

    coordinator = EcoDevices3Coordinator(hass, entry, client, system_info)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    # Registered before the platforms: extensions refer to it as the device they go through.
    coordinator.device_id = (
        dr.async_get(hass)
        .async_get_or_create_from_info(
            config_entry_id=entry.entry_id, device_info=coordinator.device_info
        )
        .id
    )
    coordinator.async_remember_x8r()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: EcoDevices3ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)

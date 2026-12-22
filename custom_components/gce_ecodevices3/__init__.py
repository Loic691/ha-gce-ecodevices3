"""The GCE EcoDevices 3 integration."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac

from .api import (
    EcoDevices3AuthError,
    EcoDevices3Client,
    EcoDevices3ConnectionError,
    EcoDevices3ResponseError,
)
from .const import DOMAIN
from .models import SystemInfo


@dataclass(slots=True)
class EcoDevices3RuntimeData:
    """Objects shared by the platforms of one config entry."""

    client: EcoDevices3Client
    system_info: SystemInfo


type EcoDevices3ConfigEntry = ConfigEntry[EcoDevices3RuntimeData]


async def async_setup_entry(hass: HomeAssistant, entry: EcoDevices3ConfigEntry) -> None:
    """Set up an EcoDevices 3 from a config entry."""
    client = EcoDevices3Client(
        async_get_clientsession(hass),
        entry.data[CONF_HOST],
        entry.data[CONF_API_KEY],
        port=entry.data[CONF_PORT],
    )
    try:
        system_info = await client.async_get_system_info()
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

    if format_mac(system_info.mac) != entry.unique_id:
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="wrong_device")

    entry.runtime_data = EcoDevices3RuntimeData(client=client, system_info=system_info)


async def async_unload_entry(hass: HomeAssistant, entry: EcoDevices3ConfigEntry) -> None:
    """Unload a config entry."""

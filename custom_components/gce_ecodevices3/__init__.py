"""The GCE EcoDevices 3 integration."""

from __future__ import annotations

import logging

from aiohttp import hdrs
from aiohttp.web import Request
from homeassistant.components import webhook
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PORT, CONF_WEBHOOK_ID, Platform
from homeassistant.core import HomeAssistant, callback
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

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]

# What a push of the device can send, but DELETE: Home Assistant refuses it on a webhook.
WEBHOOK_METHODS = (hdrs.METH_GET, hdrs.METH_POST, hdrs.METH_PUT)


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
    _async_register_webhook(hass, entry, coordinator)


@callback
def async_webhook_id(hass: HomeAssistant, entry: EcoDevices3ConfigEntry) -> str:
    """Return the webhook identifier of an entry, created the first time it is asked."""
    if CONF_WEBHOOK_ID not in entry.data:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_WEBHOOK_ID: webhook.async_generate_id()}
        )
    webhook_id: str = entry.data[CONF_WEBHOOK_ID]
    return webhook_id


@callback
def _async_register_webhook(
    hass: HomeAssistant, entry: EcoDevices3ConfigEntry, coordinator: EcoDevices3Coordinator
) -> None:
    """Let the device tell about a change at once, with a push sent from a scenario.

    The states the call carries are shown immediately, then the device is read
    now instead of at the next polling interval.
    """
    webhook_id = async_webhook_id(hass, entry)

    async def handle(hass: HomeAssistant, webhook_id: str, request: Request) -> None:  # noqa: ARG001
        """Show what the call says, then read the device; close readings are grouped."""
        _LOGGER.debug(
            "Webhook called by %s: %s with %s",
            request.remote,
            request.method,
            dict(request.query) or "no parameter",
        )
        coordinator.async_apply_push(request.query)
        await coordinator.async_request_refresh()

    webhook.async_register(
        hass,
        DOMAIN,
        entry.title,
        webhook_id,
        handle,
        local_only=True,
        allowed_methods=WEBHOOK_METHODS,
    )
    entry.async_on_unload(lambda: webhook.async_unregister(hass, webhook_id))


async def async_unload_entry(hass: HomeAssistant, entry: EcoDevices3ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)

"""Config flow for the GCE EcoDevices 3 integration."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, override

from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_API_KEY, CONF_DEVICE, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.network import NoURLAvailableError
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
import probatio

from . import async_webhook_id
from .api import (
    DEFAULT_PORT,
    EcoDevices3AuthError,
    EcoDevices3Client,
    EcoDevices3ConnectionError,
    EcoDevices3ResponseError,
)
from .const import DEFAULT_NAME, DOMAIN
from .discovery import DiscoveredDevice
from .models import SystemInfo
from .scan import async_scan

# A device that just joined the network may not answer yet: it is asked several times.
DHCP_ATTEMPTS = 4
DHCP_RETRY_DELAY = 5.0

STEP_CONNECTION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Optional(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
    }
)
STEP_API_KEY_SCHEMA = probatio.Schema(
    {
        probatio.Required(probatio.Secret(CONF_API_KEY)): str,
    }
)
STEP_MANUAL_SCHEMA = STEP_CONNECTION_SCHEMA.extend(STEP_API_KEY_SCHEMA.schema)


async def _async_probe(
    hass: HomeAssistant, data: Mapping[str, Any], errors: dict[str, str]
) -> SystemInfo | None:
    """Ask the device for its identity; fill ``errors`` when it fails."""
    try:
        client = EcoDevices3Client(
            async_get_clientsession(hass),
            data[CONF_HOST].strip(),
            data[CONF_API_KEY],
            port=data[CONF_PORT],
        )
    except ValueError:
        errors[CONF_HOST] = "invalid_host"
        return None
    try:
        return await client.async_get_system_info()
    except EcoDevices3AuthError:
        errors["base"] = "invalid_auth"
    except EcoDevices3ConnectionError:
        errors["base"] = "cannot_connect"
    except EcoDevices3ResponseError:
        errors["base"] = "invalid_response"
    return None


def _webhook_url(hass: HomeAssistant, entry: ConfigEntry) -> str:
    """Return the address a push of the device must call, as seen from the local network."""
    webhook_id = async_webhook_id(hass, entry)
    try:
        return webhook.async_generate_url(
            hass, webhook_id, allow_external=False, prefer_external=False
        )
    except NoURLAvailableError:
        # Home Assistant does not know its own address: the path alone.
        return webhook.async_generate_path(webhook_id)


class EcoDevices3ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a GCE EcoDevices 3."""

    VERSION = 1
    MINOR_VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._found: dict[str, DiscoveredDevice] = {}
        self._device: DiscoveredDevice | None = None

    @override
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Search the network, then let the user pick a device or type an address."""
        configured = self._async_current_ids(include_ignore=False)
        self._found = {
            device.mac: device
            for device in await async_scan(self.hass)
            if device.mac not in configured
        }
        if not self._found:
            return await self.async_step_manual()
        return self.async_show_menu(step_id="user", menu_options=["pick_device", "manual"])

    async def async_step_pick_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose one of the devices found on the network."""
        if user_input is not None:
            return await self._async_start_discovered(self._found[user_input[CONF_DEVICE]])
        choices = {
            mac: f"{device.host_name or DEFAULT_NAME} ({device.host})"
            for mac, device in self._found.items()
        }
        return self.async_show_form(
            step_id="pick_device",
            data_schema=probatio.Schema({probatio.Required(CONF_DEVICE): probatio.In(choices)}),
        )

    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Add a device from its address and its API key."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**user_input, CONF_HOST: user_input[CONF_HOST].strip()}
            if info := await _async_probe(self.hass, data, errors):
                await self.async_set_unique_id(format_mac(info.mac), raise_on_progress=False)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=info.host_name or DEFAULT_NAME, data=data)

        return self.async_show_form(
            step_id="manual",
            data_schema=self.add_suggested_values_to_schema(STEP_MANUAL_SCHEMA, user_input),
            errors=errors,
        )

    @override
    async def async_step_dhcp(self, discovery_info: DhcpServiceInfo) -> ConfigFlowResult:
        """Handle a device seen on the network by Home Assistant.

        The match is only the MAC prefix of the network chip, shared with other
        products: the device is asked what it is before anything is shown.
        """
        mac = format_mac(discovery_info.macaddress)
        await self.async_set_unique_id(mac)
        self._abort_if_unique_id_configured(updates={CONF_HOST: discovery_info.ip})
        for attempt in range(DHCP_ATTEMPTS):
            if attempt:
                await asyncio.sleep(DHCP_RETRY_DELAY)
            for device in await async_scan(self.hass, [discovery_info.ip]):
                if device.mac == mac:
                    return await self._async_start_discovered(device)
        return self.async_abort(reason="not_ecodevices3")

    async def _async_start_discovered(self, device: DiscoveredDevice) -> ConfigFlowResult:
        """Continue with a device found on the network: only its API key is missing."""
        await self.async_set_unique_id(device.mac)
        self._abort_if_unique_id_configured(
            updates={CONF_HOST: device.host, CONF_PORT: device.port}
        )
        self._device = device
        self.context["title_placeholders"] = {
            "name": device.host_name or DEFAULT_NAME,
            "host": device.host,
        }
        return await self.async_step_discovered()

    async def async_step_discovered(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the API key of a device found on the network."""
        device = self._device
        assert device is not None  # noqa: S101 - set by every path leading to this step
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {
                CONF_HOST: device.host,
                CONF_PORT: device.port,
                CONF_API_KEY: user_input[CONF_API_KEY],
            }
            if info := await _async_probe(self.hass, data, errors):
                if format_mac(info.mac) != device.mac:
                    return self.async_abort(reason="wrong_device")
                return self.async_create_entry(title=info.host_name or DEFAULT_NAME, data=data)

        return self.async_show_form(
            step_id="discovered",
            data_schema=STEP_API_KEY_SCHEMA,
            description_placeholders={
                "name": device.host_name or DEFAULT_NAME,
                "host": device.host,
            },
            errors=errors,
        )

    async def async_step_reauth(
        self,
        entry_data: Mapping[str, Any],  # noqa: ARG002
    ) -> ConfigFlowResult:
        """Start a reauthentication after the device refused the API key."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new API key of a known device."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            data = {**entry.data, CONF_API_KEY: user_input[CONF_API_KEY]}
            if info := await _async_probe(self.hass, data, errors):
                await self.async_set_unique_id(format_mac(info.mac))
                self._abort_if_unique_id_mismatch(reason="wrong_device")
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_API_KEY: user_input[CONF_API_KEY]}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_API_KEY_SCHEMA,
            description_placeholders={"name": entry.title, "host": entry.data[CONF_HOST]},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address of a known device."""
        errors: dict[str, str] = {}
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            updates = {**user_input, CONF_HOST: user_input[CONF_HOST].strip()}
            if info := await _async_probe(self.hass, {**entry.data, **updates}, errors):
                await self.async_set_unique_id(format_mac(info.mac))
                self._abort_if_unique_id_mismatch(reason="wrong_device")
                return self.async_update_reload_and_abort(entry, data_updates=updates)

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_CONNECTION_SCHEMA, user_input or entry.data
            ),
            description_placeholders={
                "name": entry.title,
                "webhook_url": _webhook_url(self.hass, entry),
            },
            errors=errors,
        )

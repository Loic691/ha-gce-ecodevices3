"""Config flow for the GCE EcoDevices 3 integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, override

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
import probatio

from .api import (
    DEFAULT_PORT,
    EcoDevices3AuthError,
    EcoDevices3Client,
    EcoDevices3ConnectionError,
    EcoDevices3ResponseError,
)
from .const import DEFAULT_NAME, DOMAIN
from .models import SystemInfo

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
STEP_USER_SCHEMA = STEP_CONNECTION_SCHEMA.extend(STEP_API_KEY_SCHEMA.schema)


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


class EcoDevices3ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a GCE EcoDevices 3."""

    VERSION = 1
    MINOR_VERSION = 1

    @override
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Add a device from its address and its API key."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**user_input, CONF_HOST: user_input[CONF_HOST].strip()}
            if info := await _async_probe(self.hass, data, errors):
                await self.async_set_unique_id(format_mac(info.mac))
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=info.host_name or DEFAULT_NAME, data=data)

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(STEP_USER_SCHEMA, user_input),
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
            description_placeholders={"name": entry.title},
            errors=errors,
        )

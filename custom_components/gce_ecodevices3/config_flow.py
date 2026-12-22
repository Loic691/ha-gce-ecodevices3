"""Config flow for the GCE EcoDevices 3 integration."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import logging
from typing import Any, override

from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_API_KEY, CONF_DEVICE, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
import probatio
from yarl import URL

from . import async_webhook_id
from .api import (
    DEFAULT_PORT,
    EcoDevices3AuthError,
    EcoDevices3Client,
    EcoDevices3ConnectionError,
    EcoDevices3ResponseError,
)
from .const import (
    CONF_CREATED_RULES,
    CONF_CREATED_SCENES,
    CONF_METER_PULSES,
    CONF_PULSES,
    CONF_PUSH_BEFORE,
    CONF_PUSH_ID,
    CONF_RELAYS,
    CONF_SNAPSHOT,
    CONF_X8R_RELAYS,
    DEFAULT_NAME,
    DOMAIN,
)
from .coordinator import EcoDevices3ConfigEntry
from .discovery import DiscoveredDevice
from .models import Push, SystemInfo
from .push_setup import (
    RULES_PER_ELEMENT,
    Created,
    PushSetupError,
    async_apply,
    async_missing,
    async_remove,
    async_restore,
    async_snapshot,
    elements_of,
    max_elements,
    scene_count,
)
from .scan import async_scan

# A device that just joined the network may not answer yet: it is asked several times.
_LOGGER = logging.getLogger(__name__)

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


def _local_address(hass: HomeAssistant) -> tuple[str, int] | None:
    """Return the host and the port of Home Assistant on the local network, if known."""
    try:
        url = URL(get_url(hass, allow_external=False, prefer_external=False))
    except NoURLAvailableError:
        return None
    if url.host is None or url.port is None:  # pragma: no cover - get_url gives both
        return None
    return url.host, url.port


def _choices(options: list[SelectOptionDict]) -> SelectSelector:
    """Return a list where several lines can be ticked."""
    return SelectSelector(
        SelectSelectorConfig(options=options, multiple=True, mode=SelectSelectorMode.LIST)
    )


def _label(number: int, name: str | None) -> str:
    """Return the line shown for a relay or an input."""
    return f"{number} - {name}" if name else str(number)


class EcoDevices3ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a GCE EcoDevices 3."""

    VERSION = 1
    MINOR_VERSION = 1

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> EcoDevices3OptionsFlow:
        """Return the flow that chooses what the device tells at once."""
        return EcoDevices3OptionsFlow()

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


_ELEMENT_FIELDS = (CONF_RELAYS, CONF_X8R_RELAYS, CONF_PULSES, CONF_METER_PULSES)


class EcoDevices3OptionsFlow(OptionsFlow):
    """Choose the push of the device and what it tells Home Assistant at once."""

    config_entry: EcoDevices3ConfigEntry

    def __init__(self) -> None:
        """Initialize the flow."""
        self._pushes: dict[str, Push] = {}
        self._push: Push | None = None
        self._address: tuple[str, int] = ("", 0)
        self._fields: dict[str, list[SelectOptionDict]] = {}
        self._choice: dict[str, list[str]] = {}

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,  # noqa: ARG002 - a menu or the next step
    ) -> ConfigFlowResult:
        """Offer to remove what was set, once something was."""
        options = self.config_entry.options
        # The same step under two names: nothing is to "change" before a first setup.
        choices = ["push" if CONF_PUSH_ID in options else "setup"]
        if CONF_PUSH_ID in options:
            choices.append("remove")
        if CONF_SNAPSHOT in options:
            choices.append("restore")
        if len(choices) > 1:
            return self.async_show_menu(step_id="init", menu_options=choices)
        return await self.async_step_push()

    async def async_step_setup(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose the push, when nothing is set yet."""
        return await self.async_step_push(user_input)

    async def async_step_push(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose the push of the device that will call Home Assistant."""
        if user_input is not None:
            self._push = self._pushes[user_input[CONF_PUSH_ID]]
            target = (self._push.address, self._push.port)
            if self._push.address and target != self._address:
                return await self.async_step_push_in_use()
            return await self.async_step_elements()

        address = _local_address(self.hass)
        if address is None:
            return self.async_abort(reason="no_local_address")
        self._address = address
        if reason := await self._async_read_pushes():
            return self.async_abort(reason=reason)
        options = [
            SelectOptionDict(
                value=key,
                label=" - ".join(
                    part
                    for part in (
                        push.name or key,
                        f"{push.address}:{push.port}" if push.address else None,
                    )
                    if part
                ),
            )
            for key, push in self._pushes.items()
        ]
        # No push is offered by default; only the one chosen before is shown again.
        known = str(self.config_entry.options.get(CONF_PUSH_ID, ""))
        return self.async_show_form(
            step_id="push",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(CONF_PUSH_ID): SelectSelector(
                            SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
                        )
                    }
                ),
                {CONF_PUSH_ID: known} if known in self._pushes else {},
            ),
        )

    async def _async_read_pushes(self) -> str | None:
        """Read the pushes of the device; return why the flow stops when it cannot go on."""
        try:
            pushes = await self.config_entry.runtime_data.client.async_get_pushes()
        except EcoDevices3AuthError:
            return "invalid_auth"
        except EcoDevices3ConnectionError:
            return "cannot_connect"
        except EcoDevices3ResponseError:
            return "invalid_response"
        self._pushes = {str(push.object_id): push for push in pushes}
        return None if pushes else "no_push"

    async def async_step_push_in_use(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Warn that the chosen push already calls another address."""
        push = self._push
        assert push is not None  # noqa: S101 - set by the step leading here
        if user_input is not None:
            return await self.async_step_elements()
        return self.async_show_form(
            step_id="push_in_use",
            description_placeholders={
                "push": push.name or str(push.object_id),
                "address": f"{push.address}:{push.port}",
            },
        )

    def _element_fields(self) -> dict[str, list[SelectOptionDict]]:
        """Return the relays and inputs the device can tell about, by field."""
        data = self.config_entry.runtime_data.data
        fields: dict[str, list[SelectOptionDict]] = {}
        if data.ed3.object_id is not None:
            fields[CONF_RELAYS] = [
                SelectOptionDict(value=str(relay.number), label=_label(relay.number, relay.name))
                for relay in data.ed3.relays
            ]
            for field, wired in ((CONF_PULSES, False), (CONF_METER_PULSES, True)):
                fields[field] = [
                    SelectOptionDict(
                        value=str(pulse.number), label=_label(pulse.number, pulse.name)
                    )
                    for pulse in data.ed3.pulses
                    if (pulse.logger_id is not None) is wired
                ]
        fields[CONF_X8R_RELAYS] = [
            SelectOptionDict(
                value=f"{extension.object_id}:{relay.number}",
                label=f"{extension.name or extension.index} - {_label(relay.number, relay.name)}",
            )
            for extension in data.x8r
            if extension.object_id is not None
            for relay in extension.relays
        ]
        return {field: options for field, options in fields.items() if options}

    async def async_step_elements(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Tick the relays and inputs the device must tell about at once."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._choice = {field: list(user_input.get(field, [])) for field in _ELEMENT_FIELDS}
            if not any(self._choice.values()):
                errors["base"] = "nothing_selected"
            elif self._fits() < self._ticked():
                errors["base"] = "too_many"
            else:
                return await self.async_step_confirm()
        else:
            self._fields = self._element_fields()
            if not self._fields:
                return self.async_abort(reason="nothing_to_follow")

        offered = {
            field: {option["value"] for option in options}
            for field, options in self._fields.items()
        }
        before = user_input or self.config_entry.options
        return self.async_show_form(
            step_id="elements",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Optional(field): _choices(self._fields[field])
                        for field in _ELEMENT_FIELDS
                        if field in self._fields
                    }
                ),
                {
                    field: [value for value in before.get(field, []) if value in values]
                    for field, values in offered.items()
                },
            ),
            errors=errors,
            description_placeholders={"ticked": str(self._ticked()), "fits": str(self._fits())},
        )

    def _ticked(self) -> int:
        """Return how many lines are ticked."""
        return sum(len(values) for values in self._choice.values())

    def _fits(self) -> int:
        """Return how many of the ticked lines the request of a push can carry."""
        entry = self.config_entry
        return max_elements(
            webhook.async_generate_path(async_webhook_id(self.hass, entry)),
            elements_of(self._choice, entry.runtime_data.data.ed3.object_id),
        )

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show what will be set on the device and ask for a confirmation."""
        push = self._push
        assert push is not None  # noqa: S101 - set by the first step
        entry = self.config_entry
        if user_input is not None:
            client = entry.runtime_data.client
            choice: dict[str, Any] = {CONF_PUSH_ID: push.object_id, **self._choice}
            previous = Created.from_options(entry.options)
            try:
                snapshot = await async_snapshot(client, previous)
                # Kept before the first change: it says what to create again if anything is lost.
                self.hass.config_entries.async_update_entry(
                    entry, options={**entry.options, CONF_SNAPSHOT: snapshot}
                )
                created = await async_apply(
                    client,
                    push_id=push.object_id,
                    address=self._address[0],
                    port=self._address[1],
                    webhook_path=webhook.async_generate_path(async_webhook_id(self.hass, entry)),
                    elements=elements_of(choice, entry.runtime_data.data.ed3.object_id),
                    previous=previous,
                    snapshot=snapshot,
                )
            except PushSetupError as err:
                return self._async_stop(err)
            return self.async_create_entry(
                data={**choice, **created.as_options(), CONF_SNAPSHOT: snapshot}
            )
        elements = self._ticked()
        rules = elements * RULES_PER_ELEMENT
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={
                "push": push.name or str(push.object_id),
                "address": f"{self._address[0]}:{self._address[1]}",
                "elements": str(elements),
                "rules": str(rules),
                "scenes": str(scene_count(elements)),
            },
        )

    @callback
    def _async_stop(self, err: PushSetupError) -> ConfigFlowResult:
        """End the flow after a failure, remembering what is left on the device."""
        entry = self.config_entry
        _LOGGER.warning("The setup of the push stopped: %s", err.reason)
        gone = (CONF_PUSH_BEFORE, CONF_CREATED_RULES, CONF_CREATED_SCENES)
        # With nothing left on the device, only the note of its scenes is worth keeping.
        kept = {
            key: value
            for key, value in entry.options.items()
            if (key not in gone if err.left else key == CONF_SNAPSHOT)
        }
        self.hass.config_entries.async_update_entry(
            entry, options={**kept, **(err.left.as_options() if err.left else {})}
        )
        return self.async_abort(reason=err.reason)

    async def async_step_remove(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Remove the scenes and rules created on the device."""
        entry = self.config_entry
        created = Created.from_options(entry.options)
        if user_input is not None:
            client = entry.runtime_data.client
            try:
                snapshot = await async_snapshot(client, created)
                self.hass.config_entries.async_update_entry(
                    entry, options={**entry.options, CONF_SNAPSHOT: snapshot}
                )
                await async_remove(client, created, snapshot)
            except PushSetupError as err:
                return self._async_stop(err)
            return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="remove",
            description_placeholders={
                "rules": str(len(created.rule_ids)),
                "scenes": str(len(created.scene_ids)),
            },
        )

    async def async_step_restore(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create again the scenes and rules of the user the device lost."""
        entry = self.config_entry
        client = entry.runtime_data.client
        snapshot = entry.options[CONF_SNAPSHOT]
        try:
            if user_input is not None:
                await async_restore(client, snapshot)
                # Rules created again have new identifiers: note the device as it is now.
                again = await async_snapshot(client, Created.from_options(entry.options))
                return self.async_create_entry(data={**entry.options, CONF_SNAPSHOT: again})
            scenes, rules = await async_missing(client, snapshot)
        except PushSetupError as err:
            return self.async_abort(reason=err.reason)
        if not scenes and not rules:
            return self.async_abort(reason="nothing_missing")
        return self.async_show_form(
            step_id="restore",
            description_placeholders={"rules": str(rules), "scenes": str(scenes)},
        )

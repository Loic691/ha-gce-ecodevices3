"""Config flow for the GCE EcoDevices 3 integration."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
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
    CONF_METER_PULSES,
    CONF_PULSES,
    CONF_PUSH_ID,
    CONF_PUSHES,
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
    MAX_ELEMENTS,
    RULES_PER_ELEMENT,
    Created,
    PushSetupError,
    Snapshot,
    all_created,
    async_apply,
    async_missing,
    async_remove,
    async_restore,
    async_snapshot,
    elements_of,
    groups_of,
    max_elements,
    scene_name,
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
    """Choose the pushes of the device and what each tells Home Assistant at once."""

    config_entry: EcoDevices3ConfigEntry

    def __init__(self) -> None:
        """Initialize the flow."""
        self._pushes: dict[str, Push] = {}
        self._push: Push | None = None
        self._adding = False
        self._address: tuple[str, int] = ("", 0)
        self._fields: dict[str, list[SelectOptionDict]] = {}
        self._choice: dict[str, list[str]] = {}

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,  # noqa: ARG002 - a menu or the next step
    ) -> ConfigFlowResult:
        """Offer to add a push and, once one is set, to change or to remove it."""
        options = self.config_entry.options
        choices = ["setup"]
        if groups_of(options):
            choices += ["push", "remove"]
        if CONF_SNAPSHOT in options:
            choices.append("restore")
        if len(choices) > 1:
            return self.async_show_menu(step_id="init", menu_options=choices)
        return await self.async_step_setup()

    async def async_step_setup(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose a push that is not used yet."""
        self._adding = True
        return await self.async_step_push(user_input)

    def _push_options(self, keys: Iterable[str]) -> list[SelectOptionDict]:
        """Return pushes to choose from, named and with the address they call."""
        return [
            SelectOptionDict(
                value=key,
                label=" - ".join(
                    part
                    for part in (
                        push.name or key if push else key,
                        f"{push.address}:{push.port}" if push and push.address else None,
                    )
                    if part
                ),
            )
            for key in keys
            for push in (self._pushes.get(key),)
        ]

    async def async_step_push(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose the push of the device that will call Home Assistant."""
        if user_input is not None:
            self._push = self._pushes[user_input[CONF_PUSH_ID]]
            target = (self._push.address, self._push.port)
            if self._adding and self._push.address and target != self._address:
                return await self.async_step_push_in_use()
            return await self.async_step_elements()

        address = _local_address(self.hass)
        if address is None:
            return self.async_abort(reason="no_local_address")
        self._address = address
        if reason := await self._async_read_pushes():
            return self.async_abort(reason=reason)
        set_up = groups_of(self.config_entry.options)
        # A push has one scene: one that is set is changed, not added again.
        keys = [key for key in self._pushes if (key in set_up) is not self._adding]
        if not keys:
            return self.async_abort(reason="no_free_push" if self._adding else "push_gone")
        return self.async_show_form(
            step_id="push",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_PUSH_ID): SelectSelector(
                        SelectSelectorConfig(
                            options=self._push_options(keys), mode=SelectSelectorMode.LIST
                        )
                    )
                }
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

    def _group(self) -> dict[str, Any]:
        """Return what the chosen push follows today and what was created for it."""
        assert self._push is not None  # noqa: S101 - set by the first step
        return groups_of(self.config_entry.options).get(str(self._push.object_id), {})

    def _element_fields(self) -> dict[str, list[SelectOptionDict]]:
        """Return the relays and inputs the chosen push can follow, by field.

        What another push already follows is not offered again.
        """
        assert self._push is not None  # noqa: S101 - set by the first step
        data = self.config_entry.runtime_data.data
        taken: dict[str, set[str]] = {field: set() for field in _ELEMENT_FIELDS}
        for key, group in groups_of(self.config_entry.options).items():
            if key != str(self._push.object_id):
                for field in _ELEMENT_FIELDS:
                    taken[field].update(group.get(field, ()))
        pulses = taken[CONF_PULSES] | taken[CONF_METER_PULSES]
        fields: dict[str, list[SelectOptionDict]] = {}
        if data.ed3.object_id is not None:
            fields[CONF_RELAYS] = [
                SelectOptionDict(value=str(relay.number), label=_label(relay.number, relay.name))
                for relay in data.ed3.relays
                if str(relay.number) not in taken[CONF_RELAYS]
            ]
            for field, wired in ((CONF_PULSES, False), (CONF_METER_PULSES, True)):
                fields[field] = [
                    SelectOptionDict(
                        value=str(pulse.number), label=_label(pulse.number, pulse.name)
                    )
                    for pulse in data.ed3.pulses
                    if (pulse.logger_id is not None) is wired and str(pulse.number) not in pulses
                ]
        fields[CONF_X8R_RELAYS] = [
            SelectOptionDict(
                value=value,
                label=f"{extension.name or extension.index} - {_label(relay.number, relay.name)}",
            )
            for extension in data.x8r
            if extension.object_id is not None
            for relay in extension.relays
            if (value := f"{extension.object_id}:{relay.number}") not in taken[CONF_X8R_RELAYS]
        ]
        return {field: options for field, options in fields.items() if options}

    async def async_step_elements(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Tick the relays and inputs the push must tell about at once."""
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
        before = user_input or self._group()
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
            description_placeholders={
                "ticked": str(self._ticked()),
                "fits": str(self._fits()),
                "max": str(MAX_ELEMENTS),
            },
        )

    def _ticked(self) -> int:
        """Return how many lines are ticked."""
        return sum(len(values) for values in self._choice.values())

    def _fits(self) -> int:
        """Return how many of the ticked lines the chosen push can follow."""
        assert self._push is not None  # noqa: S101 - set by the first step
        entry = self.config_entry
        return max_elements(
            webhook.async_generate_path(async_webhook_id(self.hass, entry)),
            self._push.object_id,
            elements_of(self._choice, entry.runtime_data.data.ed3.object_id),
        )

    @callback
    def _async_save(self, snapshot: Snapshot, group: dict[str, Any] | None) -> dict[str, Any]:
        """Return the options with the chosen push set to a group, or without it."""
        assert self._push is not None  # noqa: S101 - set by the first step
        groups = groups_of(self.config_entry.options)
        groups.pop(str(self._push.object_id), None)
        if group is not None:
            groups[str(self._push.object_id)] = group
        return {**({CONF_PUSHES: groups} if groups else {}), CONF_SNAPSHOT: snapshot}

    async def _async_note(self) -> Snapshot:
        """Note the scenes and rules of the user, and keep the note before any change."""
        entry = self.config_entry
        snapshot = await async_snapshot(entry.runtime_data.client, all_created(entry.options))
        # Kept before the first change: it says what to create again if anything is lost.
        self.hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_SNAPSHOT: snapshot}
        )
        return snapshot

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show what will be set on the device and ask for a confirmation."""
        push = self._push
        assert push is not None  # noqa: S101 - set by the first step
        entry = self.config_entry
        scene = scene_name(push.name, push.object_id)
        if user_input is not None:
            try:
                snapshot = await self._async_note()
            except PushSetupError as err:
                return self.async_abort(reason=err.reason)
            try:
                created = await async_apply(
                    entry.runtime_data.client,
                    push_id=push.object_id,
                    address=self._address[0],
                    port=self._address[1],
                    webhook_path=webhook.async_generate_path(async_webhook_id(self.hass, entry)),
                    elements=elements_of(self._choice, entry.runtime_data.data.ed3.object_id),
                    previous=Created.from_options(self._group()),
                    snapshot=snapshot,
                    scene=scene,
                )
            except PushSetupError as err:
                return self._async_stop(err)
            return self.async_create_entry(
                data=self._async_save(snapshot, {**self._choice, **created.as_options()})
            )
        elements = self._ticked()
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={
                "push": push.name or str(push.object_id),
                "address": f"{self._address[0]}:{self._address[1]}",
                "elements": str(elements),
                "rules": str(elements * RULES_PER_ELEMENT),
                "scene": scene,
            },
        )

    @callback
    def _async_stop(self, err: PushSetupError) -> ConfigFlowResult:
        """End the flow after a failure, remembering what is left on the device."""
        entry = self.config_entry
        _LOGGER.warning("The setup of the push stopped: %s", err.reason)
        # What the push followed before stays; a push with nothing left is forgotten.
        followed = {
            field: values
            for field, values in (self._group() or self._choice).items()
            if field in _ELEMENT_FIELDS
        }
        group = {**followed, **err.left.as_options()} if err.left else None
        self.hass.config_entries.async_update_entry(
            entry, options=self._async_save(entry.options[CONF_SNAPSHOT], group)
        )
        return self.async_abort(reason=err.reason)

    async def async_step_remove(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Remove the scene and the rules created on the device for one push."""
        entry = self.config_entry
        groups = groups_of(entry.options)
        if user_input is not None:
            key = user_input[CONF_PUSH_ID]
            self._push = self._pushes.get(key) or Push(int(key), None, None, None, None)
            try:
                snapshot = await self._async_note()
            except PushSetupError as err:
                return self.async_abort(reason=err.reason)
            try:
                await async_remove(
                    entry.runtime_data.client, Created.from_options(groups[key]), snapshot
                )
            except PushSetupError as err:
                return self._async_stop(err)
            return self.async_create_entry(data=self._async_save(snapshot, None))
        # The names are only there to tell the pushes apart: a device that does not answer
        # is found out when removing.
        await self._async_read_pushes()
        return self.async_show_form(
            step_id="remove",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(CONF_PUSH_ID): SelectSelector(
                            SelectSelectorConfig(
                                options=self._push_options(groups), mode=SelectSelectorMode.LIST
                            )
                        )
                    }
                ),
                {CONF_PUSH_ID: next(iter(groups))} if len(groups) == 1 else {},
            ),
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
                again = await async_snapshot(client, all_created(entry.options))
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

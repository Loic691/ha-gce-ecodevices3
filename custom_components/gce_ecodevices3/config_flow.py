"""Config flow for the GCE EcoDevices 3 integration."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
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
    CONF_RELAYS,
    CONF_X8R_RELAYS,
    DEFAULT_NAME,
    DOMAIN,
)
from .coordinator import EcoDevices3ConfigEntry
from .discovery import DiscoveredDevice
from .models import Push, SystemInfo
from .push_setup import (
    ELEMENT_FIELDS,
    MAX_ELEMENTS,
    RULES_PER_ELEMENT,
    Created,
    PushSetupError,
    Snapshot,
    async_apply,
    async_remove,
    async_snapshot,
    created_for,
    elements_of,
    followed_on_device,
    max_elements,
    scene_name,
    sources_of,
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


class EcoDevices3OptionsFlow(OptionsFlow):
    """Add, modify or remove a push of the device that tells Home Assistant at once.

    Nothing is remembered: each time, the device is read first. The menu shows
    what each push follows and only offers what can be done: adding when a push
    is free, modifying and removing when one is set.
    """

    config_entry: EcoDevices3ConfigEntry

    def __init__(self) -> None:
        """Initialize the flow."""
        self._pushes: dict[str, Push] = {}
        self._created: dict[str, Created] = {}
        self._followed: dict[str, dict[str, list[str]]] = {}
        self._sound: dict[str, bool] = {}
        self._key = ""
        self._address: tuple[str, int] = ("", 0)
        self._candidates: dict[str, list[SelectOptionDict]] = {}
        self._fields: dict[str, list[SelectOptionDict]] = {}
        self._choice: dict[str, list[str]] = {}

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,  # noqa: ARG002 - a menu has no input
    ) -> ConfigFlowResult:
        """Read the device, then offer to add, modify or remove a push."""
        address = _local_address(self.hass)
        if address is None:
            return self.async_abort(reason="no_local_address")
        self._address = address
        if reason := await self._async_read_device():
            return self.async_abort(reason=reason)
        return self.async_show_menu(
            step_id="init",
            # Only what can be done on the device as it is now.
            menu_options=[step for step in ("add", "change", "remove") if self._keys(step)],
            description_placeholders={
                "max": str(MAX_ELEMENTS),
                "status": "\n".join(
                    f"- {push.name or key} : {self._count(key)}"
                    for key, push in self._pushes.items()
                ),
            },
        )

    def _count(self, key: str) -> str:
        """Return what is read on the device for a push: lines followed out of the most."""
        if not self._sound[key]:
            return "?"
        return f"{sum(len(values) for values in self._followed[key].values())}/{MAX_ELEMENTS}"

    def _keys(self, step: str) -> list[str]:
        """Return the pushes a step of the menu is about.

        A free push can be added, a push that is set as it should can be modified,
        and whatever is set can be removed, sound or not.
        """
        if step == "add":
            return [key for key, created in self._created.items() if not created]
        if step == "change":
            return [key for key, created in self._created.items() if created and self._sound[key]]
        return [key for key, created in self._created.items() if created]

    def _async_choose(self, step: str) -> ConfigFlowResult:
        """Show the pushes a step of the menu is about."""
        options = [
            SelectOptionDict(
                value=key,
                label=" - ".join(
                    part
                    for part in (
                        self._pushes[key].name or key,
                        f"{self._pushes[key].address}:{self._pushes[key].port}"
                        if self._pushes[key].address
                        else None,
                        self._count(key),
                    )
                    if part
                ),
            )
            for key in self._keys(step)
        ]
        return self.async_show_form(
            step_id=step,
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_PUSH_ID): SelectSelector(
                        SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
                    )
                }
            ),
            description_placeholders={"max": str(MAX_ELEMENTS)},
        )

    async def async_step_add(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose a free push of the device, to make it call Home Assistant."""
        if user_input is None:
            return self._async_choose("add")
        self._key = user_input[CONF_PUSH_ID]
        push = self._push
        if push.address and (push.address, push.port) != self._address:
            return await self.async_step_push_in_use()
        return await self.async_step_elements()

    async def async_step_change(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose a push that is set, to change what it follows."""
        if user_input is None:
            return self._async_choose("change")
        self._key = user_input[CONF_PUSH_ID]
        return await self.async_step_elements()

    async def async_step_remove(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose a push that is set, to remove its scene and its rules."""
        if user_input is None:
            return self._async_choose("remove")
        self._key = user_input[CONF_PUSH_ID]
        if not self._sound[self._key]:
            # Nothing is repaired: the push is removed, then added again.
            return await self.async_step_repair()
        return await self.async_step_remove_confirm()

    @property
    def _push(self) -> Push:
        """Return the chosen push."""
        return self._pushes[self._key]

    @property
    def _name(self) -> str:
        """Return the name shown for the chosen push."""
        return self._push.name or self._key

    async def _async_read_device(self) -> str | None:
        """Read the pushes and what each follows; return why the flow stops, if it does."""
        entry = self.config_entry
        client = entry.runtime_data.client
        try:
            pushes = await client.async_get_pushes()
            scenes = await client.async_get_scenes()
            rules = await client.async_get_rules()
        except EcoDevices3AuthError:
            return "invalid_auth"
        except EcoDevices3ConnectionError:
            return "cannot_connect"
        except EcoDevices3ResponseError:
            return "invalid_response"
        if not pushes:
            return "no_push"
        self._candidates = self._all_fields()
        sources = sources_of(
            {
                field: [option["value"] for option in options]
                for field, options in self._candidates.items()
            },
            entry.runtime_data.data.ed3.object_id,
        )
        for push in pushes:
            key = str(push.object_id)
            created = created_for(scenes, rules, push.object_id, push.name)
            self._pushes[key] = push
            self._created[key] = created
            self._followed[key], sound = followed_on_device(scenes, rules, created, sources)
            # A push with nothing of the integration is simply free.
            self._sound[key] = sound or not created
        return None

    async def async_step_push_in_use(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Warn that the chosen push already calls another address."""
        push = self._push
        if user_input is not None:
            return await self.async_step_elements()
        return self.async_show_form(
            step_id="push_in_use",
            description_placeholders={
                "push": self._name,
                "address": f"{push.address}:{push.port}",
            },
        )

    def _all_fields(self) -> dict[str, list[SelectOptionDict]]:
        """Return every relay and input of the device that a push can follow, by field."""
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
        return fields

    def _element_fields(self) -> dict[str, list[SelectOptionDict]]:
        """Return what the chosen push can follow: not what another push already follows."""
        taken: dict[str, set[str]] = {field: set() for field in ELEMENT_FIELDS}
        for key, followed in self._followed.items():
            if key != self._key:
                for field in ELEMENT_FIELDS:
                    taken[field].update(followed[field])
        # An input is followed once, wired to a counter or not.
        pulses = taken[CONF_PULSES] | taken[CONF_METER_PULSES]
        taken[CONF_PULSES] = taken[CONF_METER_PULSES] = pulses
        fields = {
            field: [option for option in options if option["value"] not in taken[field]]
            for field, options in self._candidates.items()
        }
        return {field: options for field, options in fields.items() if options}

    async def async_step_elements(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Tick the relays and inputs the push must tell about at once."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._choice = {field: list(user_input.get(field, [])) for field in ELEMENT_FIELDS}
            if not any(self._choice.values()):
                if self._created[self._key]:
                    # Everything unticked: the push is removed.
                    return await self.async_step_remove_confirm()
                errors["base"] = "nothing_selected"
            elif self._fits() < self._ticked():
                # One scene of 12 rules per push, 2 rules per line: 6 lines (see MAX_ELEMENTS).
                errors["base"] = "too_many"
            else:
                return await self.async_step_confirm()
        else:
            self._fields = self._element_fields()
            if not self._fields:
                return self.async_abort(reason="nothing_to_follow")

        before = user_input or self._followed[self._key]
        return self.async_show_form(
            step_id="elements",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Optional(field): _choices(self._fields[field])
                        for field in ELEMENT_FIELDS
                        if field in self._fields
                    }
                ),
                {field: list(before.get(field, [])) for field in self._fields},
            ),
            errors=errors,
            description_placeholders={
                "push": self._name,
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
        entry = self.config_entry
        return max_elements(
            webhook.async_generate_path(async_webhook_id(self.hass, entry)),
            elements_of(self._choice, entry.runtime_data.data.ed3.object_id),
        )

    async def _async_write(
        self, change: Callable[[Snapshot], Awaitable[object]]
    ) -> ConfigFlowResult:
        """Run one change of the device, alone.

        ``change`` gets the scenes and rules of the user, noted just before: they
        are looked at again after each write, and everything stops if one moved.
        """
        entry = self.config_entry
        lock = entry.runtime_data.setup_lock
        if lock.locked():
            # Another window is writing: two setups at once would mix their changes.
            return self.async_abort(reason="busy")
        async with lock:
            ours = Created(
                tuple(scene for created in self._created.values() for scene in created.scene_ids),
                tuple(rule for created in self._created.values() for rule in created.rule_ids),
            )
            try:
                await change(await async_snapshot(entry.runtime_data.client, ours))
            except PushSetupError as err:
                # The cause is a message of the client: it never holds the address or the key.
                _LOGGER.warning("The setup of the push stopped: %s (%s)", err.reason, err.__cause__)
                return self.async_abort(reason=err.reason)
        # Nothing is kept: the device says what is set the next time.
        return self.async_create_entry(data={})

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show what will be set on the device and ask for a confirmation."""
        push = self._push
        entry = self.config_entry
        scene = scene_name(push.name, push.object_id)

        async def apply(snapshot: Snapshot) -> None:
            await async_apply(
                entry.runtime_data.client,
                push_id=push.object_id,
                address=self._address[0],
                port=self._address[1],
                webhook_path=webhook.async_generate_path(async_webhook_id(self.hass, entry)),
                elements=elements_of(self._choice, entry.runtime_data.data.ed3.object_id),
                previous=self._created[self._key],
                snapshot=snapshot,
                scene=scene,
            )

        if user_input is not None:
            return await self._async_write(apply)
        elements = self._ticked()
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={
                "push": self._name,
                "address": f"{self._address[0]}:{self._address[1]}",
                "elements": str(elements),
                "rules": str(elements * RULES_PER_ELEMENT),
                "scene": scene,
            },
        )

    async def _async_remove(self, step_id: str, confirmed: bool) -> ConfigFlowResult:
        """Remove the scene and the rules found on the device for the chosen push."""

        async def remove(snapshot: Snapshot) -> None:
            await async_remove(
                self.config_entry.runtime_data.client, self._created[self._key], snapshot
            )

        if confirmed:
            return await self._async_write(remove)
        return self.async_show_form(step_id=step_id, description_placeholders={"push": self._name})

    async def async_step_remove_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before removing a push, chosen in the menu or with every line unticked."""
        return await self._async_remove("remove_confirm", user_input is not None)

    async def async_step_repair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Remove a push whose scene and rules are not what they should be.

        Nothing is repaired: what is found for it is removed, then it is set again.
        """
        return await self._async_remove("repair", user_input is not None)

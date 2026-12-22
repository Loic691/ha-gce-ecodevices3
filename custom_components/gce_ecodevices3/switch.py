"""Relay switches of the GCE EcoDevices 3 and of its X-8R extensions."""

from __future__ import annotations

from typing import Any, override

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .api import EcoDevices3Error
from .const import DOMAIN
from .coordinator import EcoDevices3ConfigEntry, EcoDevices3Coordinator
from .entity import EcoDevices3Entity
from .models import Relay, X8RExtension

# Commands are sent to the device one at a time.
PARALLEL_UPDATES = 1

# The device may still report the previous state right after a command: the state
# asked for is shown until the device confirms it, at most this long, in seconds.
COMMAND_HOLD = 6.0


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - part of the platform signature
    entry: EcoDevices3ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create one switch per relay of the device and of its extensions."""
    coordinator = entry.runtime_data
    async_add_entities(
        RelaySwitch(coordinator, relay, None) for relay in coordinator.data.ed3.relays
    )
    # Kept by the coordinator: it forgets an extension removed from the device,
    # which may come back later.
    added = coordinator.x8r_with_switches

    @callback
    def add_new_extensions() -> None:
        """Create the switches of the extensions seen for the first time."""
        new = [ext for ext in coordinator.data.x8r if ext.index not in added]
        if not new:
            return
        added.update(extension.index for extension in new)
        async_add_entities(
            RelaySwitch(coordinator, relay, extension)
            for extension in new
            for relay in extension.relays
        )

    add_new_extensions()
    entry.async_on_unload(coordinator.async_add_listener(add_new_extensions))


class RelaySwitch(EcoDevices3Entity, SwitchEntity):
    """One relay, of the device itself or of one of its X-8R extensions.

    Each X-8R is a device of its own, connected through the EcoDevices 3.
    """

    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(
        self,
        coordinator: EcoDevices3Coordinator,
        relay: Relay,
        extension: X8RExtension | None,
    ) -> None:
        """Initialize the switch; ``extension`` is the X-8R holding the relay, if any."""
        prefix = "" if extension is None else f"x8r_{extension.index}_"
        super().__init__(coordinator, f"{prefix}relay_{relay.number}", extension)
        self._number = relay.number
        self._extension = None if extension is None else extension.index
        self._attr_translation_key = "relay"
        self._attr_translation_placeholders = {"name": relay.name or f"Relay {relay.number}"}
        self._asked: bool | None = None
        self._stop_holding: CALLBACK_TYPE | None = None

    def _relay(self) -> Relay | None:
        """Return the relay as last reported, ``None`` when it is no longer reported."""
        data = self.coordinator.data
        if self._extension is None:
            relays = data.ed3.relays
        else:
            relays = next((ext.relays for ext in data.x8r if ext.index == self._extension), ())
        return next((relay for relay in relays if relay.number == self._number), None)

    @property
    @override
    def available(self) -> bool:
        """Return whether the device answers and still reports this relay."""
        return super().available and self._relay() is not None

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the state reported by the device, unknown when it did not send it."""
        relay = self._relay()
        # A relay no longer reported is unavailable: its state is not shown.
        if relay is None or self._asked is not None:
            return self._asked
        return relay.is_on

    @callback
    def _forget_command(self, *_: Any) -> None:
        """Stop showing the state asked for: the device is the reference again."""
        self._asked = None
        if self._stop_holding is not None:
            self._stop_holding()
            self._stop_holding = None

    @callback
    def _command_expired(self, *_: Any) -> None:
        """Show what the device says when it never confirmed the command."""
        self._stop_holding = None
        self._forget_command()
        self.async_write_ha_state()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Drop the state asked for as soon as the device reports it."""
        relay = self._relay()
        if relay is None or relay.is_on == self._asked:
            self._forget_command()
        super()._handle_coordinator_update()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Cancel what is pending."""
        self._forget_command()
        await super().async_will_remove_from_hass()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Close the relay."""
        await self._async_set(on=True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Open the relay."""
        await self._async_set(on=False)

    async def _async_set(self, *, on: bool) -> None:
        """Send the command, show the state asked for, then read the device again."""
        client = self.coordinator.client
        try:
            if self._extension is None:
                await client.async_set_relay(self._number, on)
            else:
                await client.async_set_x8r_relay(self._extension, self._number, on)
        except EcoDevices3Error as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_failed"
            ) from err
        self._forget_command()
        self._asked = on
        self._stop_holding = async_call_later(self.hass, COMMAND_HOLD, self._command_expired)
        self.async_write_ha_state()
        await self.coordinator.async_refresh()

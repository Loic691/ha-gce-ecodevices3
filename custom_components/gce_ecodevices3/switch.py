"""Relay switches of the GCE EcoDevices 3 and of its X-8R extensions."""

from __future__ import annotations

from typing import Any, override

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import EcoDevices3Error
from .const import DOMAIN
from .coordinator import EcoDevices3ConfigEntry, EcoDevices3Coordinator
from .entity import EcoDevices3Entity
from .models import Relay, X8RExtension

# Commands are sent to the device one at a time.
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - part of the platform signature
    entry: EcoDevices3ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create one switch per relay of the device and of its extensions."""
    coordinator = entry.runtime_data
    entities = [RelaySwitch(coordinator, relay, None) for relay in coordinator.data.ed3.relays]
    entities.extend(
        RelaySwitch(coordinator, relay, extension)
        for extension in coordinator.data.x8r
        for relay in extension.relays
    )
    async_add_entities(entities)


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
        return None if relay is None else relay.is_on

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Close the relay."""
        await self._async_set(on=True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Open the relay."""
        await self._async_set(on=False)

    async def _async_set(self, *, on: bool) -> None:
        """Send the command, then read the device again to show its real state."""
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
        await self.coordinator.async_refresh()

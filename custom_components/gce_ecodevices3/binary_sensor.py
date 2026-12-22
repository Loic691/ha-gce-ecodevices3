"""State of the pulse inputs and of the memory of the GCE EcoDevices 3."""

from __future__ import annotations

from typing import Any, override

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import EcoDevices3ConfigEntry, EcoDevices3Coordinator
from .entity import EcoDevices3Entity
from .models import Pulse

# The coordinator reads the device: the entities send no request of their own.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - part of the platform signature
    entry: EcoDevices3ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create one binary sensor per pulse input, and one for the memory of the device."""
    coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = [
        PulseInput(coordinator, pulse) for pulse in coordinator.data.ed3.pulses
    ]
    if coordinator.data.memory is not None:
        entities.append(MemoryCorrupted(coordinator))
    async_add_entities(entities)


class MemoryCorrupted(EcoDevices3Entity, BinarySensorEntity):
    """Whether the device marks one of its tables (scenes, rules, pushes...) as corrupted.

    The device works the mark out when it starts: a table damaged since then is
    only told after its next restart.
    """

    _attr_translation_key = "memory_corrupted"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: EcoDevices3Coordinator) -> None:
        """Initialize the binary sensor of the memory."""
        super().__init__(coordinator, "memory_corrupted")

    def _marked(self, mark: str) -> list[str]:
        """Return the tables the device gives a mark to."""
        return [table["table"] for table in self.coordinator.data.memory or () if table[mark]]

    @property
    @override
    def is_on(self) -> bool:
        """Return whether a table is marked corrupted."""
        return bool(self._marked("corrupted"))

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Name the tables marked corrupted, and those that wait for an upgrade."""
        return {"tables": self._marked("corrupted"), "to_upgrade": self._marked("to_upgrade")}


class PulseInput(EcoDevices3Entity, BinarySensorEntity):
    """The state of one pulse input, as the device reports it.

    The device is read every few seconds: a short pulse is not seen. The entity
    suits a contact that stays in a state, not the counting of pulses.
    """

    _attr_translation_key = "pulse_input"

    def __init__(self, coordinator: EcoDevices3Coordinator, pulse: Pulse) -> None:
        """Initialize the binary sensor of one input."""
        super().__init__(coordinator, f"pulse_{pulse.number}_state")
        self._number = pulse.number
        self._attr_translation_placeholders = {"name": pulse.name or f"{pulse.number}"}

    def _pulse(self) -> Pulse | None:
        """Return the input as last reported, ``None`` when it is no longer reported."""
        for pulse in self.coordinator.data.ed3.pulses:
            if pulse.number == self._number:
                return pulse
        return None

    @property
    @override
    def available(self) -> bool:
        """Return whether the device answers and still reports this input."""
        return super().available and self._pulse() is not None

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the state reported by the device, unknown when it did not send it."""
        pulse = self._pulse()
        return None if pulse is None else pulse.is_active

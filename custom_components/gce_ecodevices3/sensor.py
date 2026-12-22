"""Sensors of the GCE EcoDevices 3 integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    UnitOfApparentPower,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import EcoDevices3ConfigEntry, EcoDevices3Coordinator
from .entity import EcoDevices3Entity
from .models import Ed3Data, Tore

# The coordinator reads the device once for every entity.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class DeviceSensorDescription(SensorEntityDescription):
    """A sensor of the device as a whole."""

    value_fn: Callable[[Ed3Data], float | None]


@dataclass(frozen=True, kw_only=True)
class ToreSensorDescription(SensorEntityDescription):
    """A sensor of one current clamp input."""

    value_fn: Callable[[Tore], float | None]


DEVICE_SENSORS: tuple[DeviceSensorDescription, ...] = (
    DeviceSensorDescription(
        key="voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda ed3: ed3.voltage,
    ),
    DeviceSensorDescription(
        key="power_factor",
        device_class=SensorDeviceClass.POWER_FACTOR,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_registry_enabled_default=False,
        value_fn=lambda ed3: ed3.power_factor,
    ),
)

TORE_SENSORS: tuple[ToreSensorDescription, ...] = (
    ToreSensorDescription(
        key="power",
        translation_key="tore_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda tore: tore.power,
    ),
    ToreSensorDescription(
        key="current",
        translation_key="tore_current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
        suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda tore: tore.current,
    ),
    ToreSensorDescription(
        key="apparent_power",
        translation_key="tore_apparent_power",
        device_class=SensorDeviceClass.APPARENT_POWER,
        native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_registry_enabled_default=False,
        value_fn=lambda tore: tore.apparent_power,
    ),
    ToreSensorDescription(
        key="power_factor",
        translation_key="tore_power_factor",
        device_class=SensorDeviceClass.POWER_FACTOR,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_registry_enabled_default=False,
        value_fn=lambda tore: tore.power_factor,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001
    entry: EcoDevices3ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the sensors of one device."""
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [
        DeviceSensor(coordinator, description) for description in DEVICE_SENSORS
    ]
    entities.extend(
        ToreSensor(coordinator, tore, description)
        for tore in coordinator.data.ed3.tores
        for description in TORE_SENSORS
    )
    async_add_entities(entities)


class DeviceSensor(EcoDevices3Entity, SensorEntity):
    """A measurement of the device as a whole."""

    entity_description: DeviceSensorDescription

    def __init__(
        self, coordinator: EcoDevices3Coordinator, description: DeviceSensorDescription
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    @override
    def native_value(self) -> float | None:
        """Return the measurement, unknown when the device did not send it."""
        return self.entity_description.value_fn(self.coordinator.data.ed3)


class ToreSensor(EcoDevices3Entity, SensorEntity):
    """A measurement of one current clamp input."""

    entity_description: ToreSensorDescription

    def __init__(
        self,
        coordinator: EcoDevices3Coordinator,
        tore: Tore,
        description: ToreSensorDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, f"tore_{tore.number}_{description.key}")
        self.entity_description = description
        self._number = tore.number
        # The name set in the device is used; it is read again on reload.
        self._attr_translation_placeholders = {"name": tore.name or f"Tore {tore.number}"}
        if not tore.rating:
            # No clamp rating configured: the input is most likely unused.
            self._attr_entity_registry_enabled_default = False

    @property
    def _tore(self) -> Tore | None:
        """Return the current data of the input, if the device still sends it."""
        for tore in self.coordinator.data.ed3.tores:
            if tore.number == self._number:
                return tore
        return None

    @property
    @override
    def available(self) -> bool:
        """Return whether the device still reports this input."""
        return super().available and self._tore is not None

    @property
    @override
    def native_value(self) -> float | None:
        """Return the measurement, unknown when the device did not send it."""
        tore = self._tore
        return None if tore is None else self.entity_description.value_fn(tore)

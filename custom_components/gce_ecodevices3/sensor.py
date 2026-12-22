"""Sensors of the GCE EcoDevices 3 integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfApparentPower,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfPressure,
    UnitOfReactiveEnergy,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import EcoDevices3ConfigEntry, EcoDevices3Coordinator, EcoDevices3Data
from .entity import EcoDevices3Entity
from .models import (
    DailyTotals,
    LoggerConfig,
    LoggerKind,
    LoggerUnit,
    Pulse,
    Tariff,
    TicConfig,
    Tore,
)

# The coordinator reads the device once for every entity.
PARALLEL_UPDATES = 0

_ML_PER_L: Final = 1000
_CENTS_PER_EURO: Final = 100
_EURO: Final = "EUR"
# The device stores a price in hundredths of a euro cent.
_TARIFF_UNITS_PER_EURO: Final = 10000


@dataclass(frozen=True, kw_only=True)
class DeviceSensorDescription(SensorEntityDescription):
    """A sensor of the device as a whole."""

    value_fn: Callable[[EcoDevices3Data], float | str | None]
    needs_tic: bool = False
    """Only created when the device has a teleinformation input."""
    needs_value: bool = False
    """Only created when the device reports a value at setup."""
    exists_fn: Callable[[EcoDevices3Data], float | str | None] | None = None
    """The value looked at for ``needs_value``, when it is not the one of the sensor."""


@dataclass(frozen=True, kw_only=True)
class ToreSensorDescription(SensorEntityDescription):
    """A sensor of one current clamp input."""

    value_fn: Callable[[Tore], float | None]


def _tic_config[T](data: EcoDevices3Data, getter: Callable[[TicConfig], T]) -> T | None:
    """Return one field of the teleinformation status, if the device still reports it."""
    return None if data.tic_config is None else getter(data.tic_config)


def _tic_mode(config: TicConfig) -> str | None:
    """Tell whether the meter talks in standard or historic mode.

    The device sends a text such as ``STANDARD OK``; anything else is unknown.
    """
    mode = (config.mode or "").upper()
    if "STANDARD" in mode:
        return "standard"
    if "HISTORI" in mode:
        return "historic"
    return None


_TEMPO_COLOURS: Final = {1: "blue", 2: "white", 3: "red"}
_TEMPO_TODAY_BIT: Final = 24
_TEMPO_TOMORROW_BIT: Final = 26


def _tempo_colour(data: EcoDevices3Data, bit: int) -> str | None:
    """Read a Tempo day colour in the status register of a standard mode meter.

    Enedis-NOI-CPT_54E, 6.2.3.14: two bits per day, 0 meaning no announcement,
    which is also what every contract other than Tempo sends.
    """
    register = data.tic.values.get("STGE") if data.tic is not None else None
    try:
        code = int(str(register), 16) >> bit & 0b11
    except ValueError:
        return None
    return _TEMPO_COLOURS.get(code)


DEVICE_SENSORS: tuple[DeviceSensorDescription, ...] = (
    DeviceSensorDescription(
        key="voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda data: data.ed3.voltage,
    ),
    DeviceSensorDescription(
        key="power_factor",
        device_class=SensorDeviceClass.POWER_FACTOR,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.ed3.power_factor,
    ),
    DeviceSensorDescription(
        key="error_status",
        translation_key="error_status",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.ed3.error_status,
    ),
    DeviceSensorDescription(
        key="tic_mode",
        translation_key="tic_mode",
        device_class=SensorDeviceClass.ENUM,
        options=["standard", "historic"],
        entity_category=EntityCategory.DIAGNOSTIC,
        needs_tic=True,
        value_fn=lambda data: _tic_config(data, _tic_mode),
    ),
    DeviceSensorDescription(
        key="tic_error_status",
        translation_key="tic_error_status",
        entity_category=EntityCategory.DIAGNOSTIC,
        needs_tic=True,
        value_fn=lambda data: _tic_config(data, lambda config: config.error_status),
    ),
    DeviceSensorDescription(
        key="tic_corrupted_frames",
        translation_key="tic_corrupted_frames",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        needs_tic=True,
        value_fn=lambda data: _tic_config(data, lambda config: config.corrupted_frames),
    ),
    DeviceSensorDescription(
        key="daily_failures",
        translation_key="daily_failures",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.daily_failures,
    ),
    DeviceSensorDescription(
        key="weather_temperature",
        translation_key="weather_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        needs_value=True,
        value_fn=lambda data: data.weather.temperature if data.weather else None,
    ),
    DeviceSensorDescription(
        key="weather_humidity",
        translation_key="weather_humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        needs_value=True,
        value_fn=lambda data: data.weather.humidity if data.weather else None,
    ),
    DeviceSensorDescription(
        key="weather_pressure",
        translation_key="weather_pressure",
        device_class=SensorDeviceClass.ATMOSPHERIC_PRESSURE,
        native_unit_of_measurement=UnitOfPressure.HPA,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        needs_value=True,
        value_fn=lambda data: data.weather.pressure if data.weather else None,
    ),
    DeviceSensorDescription(
        key="weather_wind_speed",
        translation_key="weather_wind_speed",
        device_class=SensorDeviceClass.WIND_SPEED,
        native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        needs_value=True,
        value_fn=lambda data: data.weather.wind_speed if data.weather else None,
    ),
    DeviceSensorDescription(
        key="weather_clouds",
        translation_key="weather_clouds",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        needs_value=True,
        value_fn=lambda data: data.weather.clouds if data.weather else None,
    ),
    DeviceSensorDescription(
        key="tic_tempo_today",
        translation_key="tic_tempo_today",
        device_class=SensorDeviceClass.ENUM,
        options=list(_TEMPO_COLOURS.values()),
        needs_value=True,
        value_fn=lambda data: _tempo_colour(data, _TEMPO_TODAY_BIT),
    ),
    DeviceSensorDescription(
        key="tic_tempo_tomorrow",
        translation_key="tic_tempo_tomorrow",
        device_class=SensorDeviceClass.ENUM,
        options=list(_TEMPO_COLOURS.values()),
        # Tomorrow is unknown part of the day: only today tells a Tempo contract.
        needs_value=True,
        value_fn=lambda data: _tempo_colour(data, _TEMPO_TOMORROW_BIT),
        exists_fn=lambda data: _tempo_colour(data, _TEMPO_TODAY_BIT),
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
        DeviceSensor(coordinator, description)
        for description in DEVICE_SENSORS
        if (not description.needs_tic or coordinator.data.tic_config is not None)
        and (
            not description.needs_value
            or (description.exists_fn or description.value_fn)(coordinator.data) is not None
        )
    ]
    entities.extend(
        ToreSensor(coordinator, tore, description)
        for tore in coordinator.data.ed3.tores
        for description in TORE_SENSORS
    )
    if (tic := coordinator.data.tic) is not None:
        entities.extend(
            TicSensor(coordinator, description, label)
            for description in TIC_SENSORS
            for label in description.labels
            if label in tic.values
        )
        entities.extend(
            TicSensor(coordinator, TIC_OTHER, label)
            for label in tic.values
            if label not in _TIC_KNOWN_LABELS
        )
    entities.extend(
        LoggerSensor(coordinator, logger)
        for logger in coordinator.loggers
        if logger.unit is not None
    )
    entities.extend(
        LoggerCostSensor(coordinator, logger)
        for logger in coordinator.loggers
        if logger.unit is not None
    )
    for logger in coordinator.daily_loggers():
        entities.append(LoggerDailySensor(coordinator, logger))
        entities.append(LoggerDailyCostSensor(coordinator, logger))
    entities.extend(
        TariffSensor(coordinator, tariff)
        for tariff in coordinator.data.tariffs.values()
        if tariff.unit is not None
    )
    water = {logger.logger_id for logger in coordinator.loggers if logger.unit is LoggerUnit.LITER}
    entities.extend(
        PulseFlowSensor(coordinator, pulse)
        for pulse in coordinator.data.ed3.pulses
        if pulse.logger_id in water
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
    def native_value(self) -> float | str | None:
        """Return the value, unknown when the device did not send it."""
        return self.entity_description.value_fn(self.coordinator.data)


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


@dataclass(frozen=True, kw_only=True)
class TicSensorDescription(SensorEntityDescription):
    """A sensor showing one label of the teleinformation frame."""

    labels: tuple[str, ...]
    """Labels of the frame using this description; one sensor is created per label present."""
    index_from: int | None = None
    """Position in the label where a counter number starts, for series like EASF01."""
    hide_when_zero: bool = False
    """Disable by default when the first value read is 0 (unused index)."""


def _energy(key: str, labels: tuple[str, ...], **kwargs: Any) -> TicSensorDescription:
    """Describe an ever increasing energy index of the meter, in Wh."""
    return TicSensorDescription(
        key=key,
        translation_key=key,
        labels=labels,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        **kwargs,
    )


def _measure(
    key: str,
    labels: tuple[str, ...],
    device_class: SensorDeviceClass,
    unit: str,
    **kwargs: Any,
) -> TicSensorDescription:
    """Describe an instantaneous measurement of the meter."""
    return TicSensorDescription(
        key=key,
        translation_key=key,
        labels=labels,
        device_class=device_class,
        native_unit_of_measurement=unit,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        **kwargs,
    )


def _plain(key: str, labels: tuple[str, ...], **kwargs: Any) -> TicSensorDescription:
    """Describe a label shown as the meter sends it, without unit."""
    return TicSensorDescription(key=key, translation_key=key, labels=labels, **kwargs)


_HISTORIC_INDEXES: tuple[str, ...] = (
    "BASE",
    "HCHC",
    "HCHP",
    "EJPHN",
    "EJPHPM",
    "BBRHCJB",
    "BBRHPJB",
    "BBRHCJW",
    "BBRHPJW",
    "BBRHCJR",
    "BBRHPJR",
)

TIC_SENSORS: tuple[TicSensorDescription, ...] = (
    # Standard mode (Linky)
    _energy("tic_total_consumption", ("EAST",)),
    _energy(
        "tic_supplier_index",
        tuple(f"EASF{number:02d}" for number in range(1, 11)),
        index_from=4,
        hide_when_zero=True,
    ),
    _energy(
        "tic_distributor_index",
        tuple(f"EASD{number:02d}" for number in range(1, 5)),
        index_from=4,
        entity_registry_enabled_default=False,
    ),
    _energy("tic_total_injection", ("EAIT",), hide_when_zero=True),
    _measure(
        "tic_apparent_power",
        ("SINSTS", "SINSTS1", "SINSTS2", "SINSTS3", "PAPP"),
        SensorDeviceClass.APPARENT_POWER,
        UnitOfApparentPower.VOLT_AMPERE,
    ),
    _measure(
        "tic_injected_apparent_power",
        ("SINSTI",),
        SensorDeviceClass.APPARENT_POWER,
        UnitOfApparentPower.VOLT_AMPERE,
    ),
    _measure(
        "tic_current",
        ("IRMS1", "IRMS2", "IRMS3", "IINST"),
        SensorDeviceClass.CURRENT,
        UnitOfElectricCurrent.AMPERE,
    ),
    _measure(
        "tic_voltage",
        ("URMS1", "URMS2", "URMS3"),
        SensorDeviceClass.VOLTAGE,
        UnitOfElectricPotential.VOLT,
    ),
    _measure(
        "tic_subscribed_power",
        ("PREF",),
        SensorDeviceClass.APPARENT_POWER,
        UnitOfApparentPower.KILO_VOLT_AMPERE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    _measure(
        "tic_subscribed_current",
        ("ISOUSC",),
        SensorDeviceClass.CURRENT,
        UnitOfElectricCurrent.AMPERE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    _plain("tic_tariff", ("LTARF", "PTEC")),
    _measure(
        "tic_max_power_today",
        ("SMAXSN",),
        SensorDeviceClass.APPARENT_POWER,
        UnitOfApparentPower.VOLT_AMPERE,
        entity_registry_enabled_default=False,
    ),
    _measure(
        "tic_max_power_yesterday",
        ("SMAXSN1",),
        SensorDeviceClass.APPARENT_POWER,
        UnitOfApparentPower.VOLT_AMPERE,
        entity_registry_enabled_default=False,
    ),
    _measure(
        "tic_max_injected_power_today",
        ("SMAXIN",),
        SensorDeviceClass.APPARENT_POWER,
        UnitOfApparentPower.VOLT_AMPERE,
        entity_registry_enabled_default=False,
    ),
    _measure(
        "tic_max_injected_power_yesterday",
        ("SMAXIN1",),
        SensorDeviceClass.APPARENT_POWER,
        UnitOfApparentPower.VOLT_AMPERE,
        entity_registry_enabled_default=False,
    ),
    _measure(
        "tic_load_curve",
        ("CCASN", "CCASN1"),
        SensorDeviceClass.POWER,
        UnitOfPower.WATT,
        entity_registry_enabled_default=False,
    ),
    _measure(
        "tic_injected_load_curve",
        ("CCAIN", "CCAIN1"),
        SensorDeviceClass.POWER,
        UnitOfPower.WATT,
        entity_registry_enabled_default=False,
    ),
    _measure(
        "tic_average_voltage",
        ("UMOY1", "UMOY2", "UMOY3"),
        SensorDeviceClass.VOLTAGE,
        UnitOfElectricPotential.VOLT,
        entity_registry_enabled_default=False,
    ),
    _measure(
        "tic_cutoff_power",
        ("PCOUP",),
        SensorDeviceClass.APPARENT_POWER,
        UnitOfApparentPower.KILO_VOLT_AMPERE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TicSensorDescription(
        key="tic_reactive_energy",
        translation_key="tic_reactive_energy",
        labels=("ERQ1", "ERQ2", "ERQ3", "ERQ4"),
        index_from=3,
        device_class=SensorDeviceClass.REACTIVE_ENERGY,
        native_unit_of_measurement=UnitOfReactiveEnergy.VOLT_AMPERE_REACTIVE_HOUR,
        suggested_unit_of_measurement=UnitOfReactiveEnergy.KILO_VOLT_AMPERE_REACTIVE_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        entity_registry_enabled_default=False,
    ),
    # Tariff calendar: plain values, as sent by the meter
    _plain("tic_tariff_number", ("NTARF",), entity_registry_enabled_default=False),
    _plain("tic_day_number", ("NJOURF",), entity_registry_enabled_default=False),
    _plain("tic_next_day_number", ("NJOURF1",), entity_registry_enabled_default=False),
    _plain("tic_tariff_calendar", ("NGTF", "OPTARIF"), entity_registry_enabled_default=False),
    _plain(
        "tic_mobile_peak_start",
        ("DPM1", "DPM2", "DPM3"),
        index_from=3,
        entity_registry_enabled_default=False,
    ),
    _plain(
        "tic_mobile_peak_end",
        ("FPM1", "FPM2", "FPM3"),
        index_from=3,
        entity_registry_enabled_default=False,
    ),
    _plain(
        "tic_status_register",
        ("STGE",),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    _plain(
        "tic_message",
        ("MSG1", "MSG2"),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    _plain(
        "tic_relay",
        ("RELAIS",),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    _plain(
        "tic_version",
        ("VTIC",),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    _plain(
        "tic_meter_address",
        ("ADSC", "ADCO"),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    _plain(
        "tic_delivery_point",
        ("PRM",),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    # Historic mode
    _energy("tic_historic_index", _HISTORIC_INDEXES, hide_when_zero=True),
)


# Any label not described above is still reported, as the meter sends it.
TIC_OTHER = _plain("tic_other", (), entity_registry_enabled_default=False)
_TIC_KNOWN_LABELS = frozenset(label for description in TIC_SENSORS for label in description.labels)


class TicSensor(EcoDevices3Entity, SensorEntity):
    """One label of the teleinformation frame of the electricity meter."""

    entity_description: TicSensorDescription

    def __init__(
        self,
        coordinator: EcoDevices3Coordinator,
        description: TicSensorDescription,
        label: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, f"tic_{label.lower()}")
        self.entity_description = description
        self._label = label
        number = label[description.index_from :].lstrip("0") if description.index_from else label
        self._attr_translation_placeholders = {"label": label, "index": number}
        if description.hide_when_zero and not self.native_value:
            self._attr_entity_registry_enabled_default = False

    @property
    @override
    def suggested_object_id(self) -> str:
        """Name the entity ID after the label only, whatever the displayed name."""
        return f"tic {self._label}"

    @property
    @override
    def native_value(self) -> float | str | None:
        """Return the value of the label; an energy index is never reported as 0."""
        tic = self.coordinator.data.tic
        value = None if tic is None else tic.values.get(self._label)
        if self.entity_description.device_class is None:
            return None if value is None else str(value)
        if isinstance(value, str):
            return None
        if self.entity_description.state_class is SensorStateClass.TOTAL_INCREASING and not value:
            return None
        return value


class LoggerSensor(EcoDevices3Entity, SensorEntity):
    """The ever increasing index of one counter of the device."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator: EcoDevices3Coordinator, logger: LoggerConfig) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, f"logger_{logger.position}_index")
        self._logger_id = logger.logger_id
        self._is_water = logger.unit is LoggerUnit.LITER
        self._attr_translation_placeholders = {
            "name": logger.name or f"{logger.position + 1}",
        }
        if self._is_water:
            self._attr_translation_key = "logger_water"
            self._attr_device_class = SensorDeviceClass.WATER
            self._attr_native_unit_of_measurement = UnitOfVolume.LITERS
            self._attr_suggested_display_precision = 0
        else:
            self._attr_translation_key = "logger_energy"
            self._attr_device_class = SensorDeviceClass.ENERGY
            self._attr_native_unit_of_measurement = UnitOfEnergy.WATT_HOUR
            self._attr_suggested_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
            self._attr_suggested_display_precision = 1
        # Counters fed by the meter repeat its own indexes; unused ones stay at 0.
        if logger.kind is LoggerKind.TIC or self.native_value is None:
            self._attr_entity_registry_enabled_default = False

    @property
    @override
    def native_value(self) -> float | None:
        """Return the index in Wh or L; an index is never reported as 0."""
        state = self.coordinator.data.logger_states.get(self._logger_id)
        if state is None or not state.index or state.index < 0:
            return None
        # The device counts volumes in mL.
        return state.index / _ML_PER_L if self._is_water else state.index


class LoggerCostSensor(EcoDevices3Entity, SensorEntity):
    """The ever increasing cost of one counter, computed by the device from its tariffs."""

    _attr_translation_key = "logger_cost"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = _EURO
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: EcoDevices3Coordinator, logger: LoggerConfig) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, f"logger_{logger.position}_cost")
        self._logger_id = logger.logger_id
        self._attr_translation_placeholders = {
            "name": logger.name or f"{logger.position + 1}",
        }
        # A counter without a tariff on the device never costs anything.
        if not self.native_value:
            self._attr_entity_registry_enabled_default = False

    @property
    @override
    def native_value(self) -> float | None:
        """Return the cost in euros; the device counts euro cents."""
        state = self.coordinator.data.logger_states.get(self._logger_id)
        if state is None or state.price_index is None or state.price_index < 0:
            return None
        return state.price_index / _CENTS_PER_EURO


class _LoggerDailyBase(EcoDevices3Entity, SensorEntity):
    """What one counter did since the start of the day, as logged by the device."""

    def __init__(
        self, coordinator: EcoDevices3Coordinator, logger: LoggerConfig, suffix: str
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, f"logger_{logger.position}_{suffix}")
        self._logger_id = logger.logger_id
        self._attr_translation_placeholders = {
            "name": logger.name or f"{logger.position + 1}",
        }

    def _totals(self) -> DailyTotals | None:
        """Return the totals of the current day; those of a past day are not reported."""
        totals = self.coordinator.data.daily.get(self._logger_id)
        if totals is None or totals.day != dt_util.now().date():
            return None
        return totals


class LoggerDailySensor(_LoggerDailyBase):
    """The consumption of one counter since the start of the day."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator: EcoDevices3Coordinator, logger: LoggerConfig) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, logger, "today")
        if logger.unit is LoggerUnit.LITER:
            self._attr_translation_key = "logger_water_today"
            self._attr_device_class = SensorDeviceClass.WATER
            self._attr_native_unit_of_measurement = UnitOfVolume.LITERS
            self._attr_suggested_display_precision = 0
        else:
            self._attr_translation_key = "logger_energy_today"
            self._attr_device_class = SensorDeviceClass.ENERGY
            self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
            self._attr_suggested_display_precision = 2

    @property
    @override
    def native_value(self) -> float | None:
        """Return the consumption of the day, in kWh or L."""
        totals = self._totals()
        return None if totals is None else totals.quantity


class LoggerDailyCostSensor(_LoggerDailyBase):
    """The cost of one counter since the start of the day."""

    _attr_translation_key = "logger_cost_today"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = _EURO
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: EcoDevices3Coordinator, logger: LoggerConfig) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, logger, "cost_today")
        # A counter without a tariff on the device never costs anything.
        state = coordinator.data.logger_states.get(logger.logger_id)
        if state is None or not state.price_index:
            self._attr_entity_registry_enabled_default = False

    @property
    @override
    def native_value(self) -> float | None:
        """Return the cost of the day, in euros."""
        totals = self._totals()
        return None if totals is None else totals.cost

    @property
    @override
    def last_reset(self) -> datetime | None:
        """Return the start of the day the cost belongs to."""
        return dt_util.start_of_local_day()


class TariffSensor(EcoDevices3Entity, SensorEntity):
    """The price of one kWh entered on the device."""

    _attr_translation_key = "tariff"
    _attr_native_unit_of_measurement = f"{_EURO}/{UnitOfEnergy.KILO_WATT_HOUR}"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 4
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: EcoDevices3Coordinator, tariff: Tariff) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, f"tariff_{tariff.position}")
        self._tariff_id = tariff.tariff_id
        self._attr_translation_placeholders = {
            "name": tariff.name or f"{tariff.position + 1}",
        }

    @property
    @override
    def native_value(self) -> float | None:
        """Return the price in euros per kWh."""
        tariff = self.coordinator.data.tariffs.get(self._tariff_id)
        if tariff is None or tariff.value is None or tariff.value < 0:
            return None
        return tariff.value / _TARIFF_UNITS_PER_EURO


class PulseFlowSensor(EcoDevices3Entity, SensorEntity):
    """The instantaneous flow of a pulse input that counts water."""

    _attr_translation_key = "pulse_flow"
    _attr_device_class = SensorDeviceClass.VOLUME_FLOW_RATE
    _attr_native_unit_of_measurement = UnitOfVolumeFlowRate.LITERS_PER_MINUTE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: EcoDevices3Coordinator, pulse: Pulse) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, f"pulse_{pulse.number}_flow")
        self._number = pulse.number
        self._attr_translation_placeholders = {"name": pulse.name or f"{pulse.number}"}

    @property
    @override
    def native_value(self) -> float | None:
        """Return the flow in L/min; the device reports mL/min."""
        for pulse in self.coordinator.data.ed3.pulses:
            if pulse.number == self._number and pulse.instant is not None:
                return pulse.instant / _ML_PER_L
        return None

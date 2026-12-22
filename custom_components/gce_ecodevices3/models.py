"""Typed data returned by the GCE EcoDevices 3 API client.

Values are kept in the units used by the device API. A value that is missing
or not a valid number is ``None``: it is never replaced by ``0``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import IntEnum, StrEnum

# An object identifier is ``(object type << 16) + index``.
_INDEX_MASK = 0xFFFF


class LoggerUnit(IntEnum):
    """Unit of a counter index, as configured on the device."""

    WATT_HOUR = 0
    LITER = 1


class TariffUnit(IntEnum):
    """What a tariff prices, as configured on the device.

    Only the price of one kWh is known for sure: the other codes sent by the
    device do not match its documentation.
    """

    KILO_WATT_HOUR = 1


class LoggerKind(StrEnum):
    """Kind of a counter, derived from its predefined position."""

    TIC = "tic"
    CONSUMPTION = "consumption"
    INJECTION = "injection"
    PRODUCTION = "production"
    STORAGE = "storage"
    WATER = "water"
    GAS = "gas"
    UNKNOWN = "unknown"


_LOGGER_KIND_RANGES: tuple[tuple[range, LoggerKind], ...] = (
    (range(11), LoggerKind.TIC),
    (range(11, 19), LoggerKind.CONSUMPTION),
    (range(19, 20), LoggerKind.INJECTION),
    (range(20, 22), LoggerKind.PRODUCTION),
    (range(22, 25), LoggerKind.STORAGE),
    (range(25, 28), LoggerKind.WATER),
    (range(28, 30), LoggerKind.GAS),
)


@dataclass(frozen=True, slots=True)
class SystemInfo:
    """Identity of the device."""

    mac: str
    """MAC address, lower case, colon separated."""
    product_name: str | None
    family: str | None
    host_name: str | None
    firmware_version: str | None
    compiled: str | None


@dataclass(frozen=True, slots=True)
class Tore:
    """One current clamp input."""

    number: int
    """Input number, starting at 1."""
    name: str | None
    rating: float | None
    """Clamp rating, in A."""
    logger_id: int | None
    """Identifier of the counter fed by the positive flow."""
    negative_logger_id: int | None
    """Identifier of the counter fed by the negative flow."""
    current: float | None
    """RMS current, in mA."""
    power: float | None
    """Active power, in W, negative when flowing backwards."""
    apparent_power: float | None
    """Apparent power, in VA."""
    power_factor: float | None
    """Power factor, in %."""


@dataclass(frozen=True, slots=True)
class Pulse:
    """One pulse input."""

    number: int
    """Input number, starting at 1."""
    name: str | None
    weight: float | None
    """Quantity counted for one pulse, in the unit of the linked counter."""
    logger_id: int | None
    is_active: bool | None
    count: float | None
    instant: float | None
    """Instantaneous flow computed by the device."""
    consumption: float | None


@dataclass(frozen=True, slots=True)
class Relay:
    """One relay output."""

    number: int
    """Relay number, starting at 1."""
    name: str | None
    is_on: bool | None


@dataclass(frozen=True, slots=True)
class Ed3Data:
    """Configuration and state of the main device object."""

    object_id: int | None
    name: str | None
    error_status: str | None
    voltage: float | None
    """Mains voltage, in V."""
    power_factor: float | None
    """Global power factor, in %."""
    tores: tuple[Tore, ...]
    pulses: tuple[Pulse, ...]
    relays: tuple[Relay, ...]


@dataclass(frozen=True, slots=True)
class TicConfig:
    """Configuration of the teleinformation input."""

    object_id: int | None
    name: str | None
    mode: str | None
    tariff: str | None
    option: str | None
    error_status: str | None
    corrupted_frames: int | None
    logger_ids: tuple[int, ...]
    """Identifiers of the counters fed by the teleinformation."""


@dataclass(frozen=True, slots=True)
class TicData:
    """Last teleinformation frame, keyed by its label."""

    object_id: int | None
    values: dict[str, int | float | str]
    """Labels as sent by the meter; text values are stripped."""


@dataclass(frozen=True, slots=True)
class LoggerConfig:
    """Configuration of one counter."""

    logger_id: int
    name: str | None
    source_id: int | None
    unit: LoggerUnit | None

    @property
    def position(self) -> int:
        """Position of the counter on the device, starting at 0."""
        return self.logger_id & _INDEX_MASK

    @property
    def kind(self) -> LoggerKind:
        """Kind of counter, derived from its position."""
        for positions, kind in _LOGGER_KIND_RANGES:
            if self.position in positions:
                return kind
        return LoggerKind.UNKNOWN


@dataclass(frozen=True, slots=True)
class LoggerState:
    """State of one counter."""

    logger_id: int
    index: float | None
    """Ever increasing index, in Wh or mL depending on the counter unit."""
    price_index: float | None
    """Ever increasing cost, in euro cents."""
    average: float | None
    """Average over the current 5 minute window."""
    maximum: float | None
    minimum: float | None


@dataclass(frozen=True, slots=True)
class Tariff:
    """One tariff entered on the device."""

    tariff_id: int
    name: str | None
    value: float | None
    """Price of one unit, in hundredths of a euro cent."""
    unit: TariffUnit | None
    """``None`` when the device does not say what the tariff prices."""

    @property
    def position(self) -> int:
        """Position of the tariff on the device, starting at 0."""
        return self.tariff_id & _INDEX_MASK


@dataclass(frozen=True, slots=True)
class Weather:
    """Current weather shown on the dashboard of the device.

    The device gets it from an online service for the place entered in its
    settings: it is not measured by the device.
    """

    temperature: float | None
    """In degrees Celsius."""
    humidity: float | None
    """In percent."""
    pressure: float | None
    """In hectopascals."""
    wind_speed: float | None
    """In kilometres per hour."""
    clouds: float | None
    """Cloud cover, in percent."""


@dataclass(frozen=True, slots=True)
class PeriodLog:
    """Logged values of one counter over a period."""

    values: tuple[float | None, ...]
    timestamps: tuple[int | None, ...]
    total: float | None
    """Total over the period, in the requested unit."""


@dataclass(frozen=True, slots=True)
class DailyTotals:
    """What one counter measured and cost since the start of a day."""

    day: date
    """Local day the totals belong to."""
    quantity: float | None
    """Consumption of the day, in kWh or L depending on the counter unit."""
    cost: float | None
    """Cost of the day, in euros."""


@dataclass(frozen=True, slots=True)
class X8RExtension:
    """One X-8R relay extension."""

    index: int
    """Position of the extension on the device, starting at 0."""
    object_id: int | None
    name: str | None
    code: str | None
    """Unique code of the extension."""
    error_status: str | None
    relays: tuple[Relay, ...]


@dataclass(frozen=True, slots=True)
class Push:
    """One push object: an HTTP call the device can send.

    The path it calls and its credentials are not read.
    """

    object_id: int
    name: str | None
    address: str | None
    port: int | None
    method: str | None


@dataclass(frozen=True, slots=True)
class Rule:
    """One rule of the scenario engine."""

    object_id: int
    name: str | None
    inputs: tuple[int, ...]
    """Operators and sources of the event, in the order of the editor."""
    outputs: tuple[int, ...]
    """Actions and targets of the result, without the unused slots."""
    is_enabled: bool | None


@dataclass(frozen=True, slots=True)
class Scene:
    """One scene of the scenario engine: a group of rules."""

    object_id: int
    name: str | None
    rule_ids: tuple[int, ...]
    is_enabled: bool | None

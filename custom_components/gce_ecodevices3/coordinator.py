"""Data update coordinator for the GCE EcoDevices 3 integration."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import logging
import random
from typing import Any, override

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo, format_mac
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    EcoDevices3AuthError,
    EcoDevices3Client,
    EcoDevices3ConnectionError,
    EcoDevices3ResponseError,
)
from .const import DEFAULT_NAME, DOMAIN, MANUFACTURER, MODEL
from .models import (
    DailyTotals,
    Ed3Data,
    LoggerConfig,
    LoggerKind,
    LoggerState,
    SystemInfo,
    Tariff,
    TicConfig,
    TicData,
    Weather,
    X8RExtension,
)
from .push_setup import pulse_key, pushed_states, relay_key, x8r_key
from .scan import async_update_address

_LOGGER = logging.getLogger(__name__)

# The device refreshes its measurements about once per second and answers a
# request in a few tens of milliseconds on a local network. Ten seconds keeps
# power readings useful for automations without loading its small web server;
# what must be seen at once (a relay, an input) is told by a push of the device.
UPDATE_INTERVAL = timedelta(seconds=10)
# A push of the device asks for a reading at once. Pushes closer than this, in
# seconds, are answered by one reading: two changes a few seconds apart are both
# seen at once, and a burst of pushes cannot flood the device.
PUSH_COOLDOWN = 1.0
# Counters and diagnostics only move slowly: they are read less often than the measurements.
LOGGERS_INTERVAL = timedelta(seconds=30)
# Totals of the day cost two requests per counter: they are read every few minutes.
DAILY_INTERVAL = timedelta(minutes=5)
# The device only works out which table is corrupted when it starts: its memory is
# read once an hour, at a moment that varies so that it does not always fall together
# with the other readings.
MEMORY_INTERVAL = timedelta(hours=1)
MEMORY_SPREAD = timedelta(minutes=10)
# An extension is only forgotten once the device has left it out this many times
# in a row: one odd answer must not delete a device and its entities.
X8R_GONE_AFTER = 6
# How often an unreachable device is searched for on the network.
SEARCH_INTERVAL = timedelta(minutes=5)

type EcoDevices3ConfigEntry = ConfigEntry[EcoDevices3Coordinator]


@dataclass(frozen=True, slots=True)
class EcoDevices3Data:
    """Everything read from the device during one update."""

    ed3: Ed3Data
    tic: TicData | None
    """Last teleinformation frame, ``None`` when the device has no such input."""
    tic_config: TicConfig | None
    """Status of the teleinformation input, ``None`` when the device has no such input."""
    x8r: tuple[X8RExtension, ...]
    """X-8R relay extensions, empty when the device has none."""
    logger_states: dict[int, LoggerState]
    """State of the counters, keyed by counter identifier."""
    tariffs: dict[int, Tariff]
    """Tariffs entered on the device, keyed by tariff identifier."""
    weather: Weather | None
    """Weather of the dashboard, ``None`` when the device has none."""
    daily: dict[int, DailyTotals]
    """Totals of the day of the counters in use, keyed by counter identifier."""
    daily_failures: int
    """Number of totals of the day the device failed to give since the entry was loaded."""
    memory: tuple[dict[str, Any], ...] | None = None
    """How full each table of the device is and whether it is marked corrupted, if it says."""


class EcoDevices3Coordinator(DataUpdateCoordinator[EcoDevices3Data]):
    """Read the device at a fixed interval for all the entities."""

    config_entry: EcoDevices3ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: EcoDevices3ConfigEntry,
        client: EcoDevices3Client,
        system_info: SystemInfo,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
            always_update=False,
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=PUSH_COOLDOWN, immediate=True
            ),
        )
        self.client = client
        self.system_info = system_info
        mac = format_mac(system_info.mac)
        self._mac = mac
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, mac)},
            connections={(CONNECTION_NETWORK_MAC, mac)},
            name=system_info.host_name or DEFAULT_NAME,
            manufacturer=MANUFACTURER,
            model=MODEL,
            sw_version=system_info.firmware_version,
            configuration_url=client.base_url,
        )
        """Description of the EcoDevices 3 itself."""
        self.device_id: str | None = None
        """Registry identifier of the EcoDevices 3, set when the entry is loaded."""
        self._next_search = 0.0
        self.loggers: tuple[LoggerConfig, ...] = ()
        """Configuration of the counters, read when the entry is loaded."""
        self._loggers_known = False
        self._tic_config: TicConfig | None = None
        self._logger_states: dict[int, LoggerState] = {}
        self._tariffs: dict[int, Tariff] = {}
        self._weather: Weather | None = None
        self._has_weather = True
        self._memory: tuple[dict[str, Any], ...] | None = None
        self._has_memory = True
        self._next_memory = 0.0
        self._daily: dict[int, DailyTotals] = {}
        self._daily_failures = 0
        self._next_daily = 0.0
        self._next_slow = 0.0
        self._has_x8r = True
        self.setup_lock = asyncio.Lock()
        """Held while Configure writes to the device: one setup at a time."""
        self.x8r_known: set[int] = set()
        """Positions of the extensions that have a device in Home Assistant."""
        self._x8r_missing: dict[int, int] = {}
        self.x8r_with_switches: set[int] = set()
        """Positions of the extensions whose switches exist; emptied of a removed one."""

    @callback
    def async_apply_push(self, query: Mapping[str, str]) -> None:
        """Show at once the states a push of the device carries.

        The reading that follows confirms them: a state that is not the one of
        the device does not last.
        """
        data = self.data
        states = pushed_states(query)
        if not states:
            return
        ed3 = replace(
            data.ed3,
            relays=tuple(
                replace(relay, is_on=states.get(relay_key(relay.number), relay.is_on))
                for relay in data.ed3.relays
            ),
            pulses=tuple(
                replace(pulse, is_active=states.get(pulse_key(pulse.number), pulse.is_active))
                for pulse in data.ed3.pulses
            ),
        )
        x8r = tuple(
            replace(
                extension,
                relays=tuple(
                    replace(
                        relay,
                        is_on=states.get(x8r_key(extension.index, relay.number), relay.is_on),
                    )
                    for relay in extension.relays
                ),
            )
            for extension in data.x8r
        )
        pushed = replace(data, ed3=ed3, x8r=x8r)
        if pushed != data:
            self.data = pushed
            self.async_update_listeners()

    @override
    async def _async_update_data(self) -> EcoDevices3Data:
        """Read the device."""
        try:
            now = self.hass.loop.time()
            slow = now >= self._next_slow
            if slow:
                if not self._loggers_known:
                    # The list of counters does not change while running: read once.
                    self.loggers = await self.client.async_get_loggers()
                    self._loggers_known = True
                self._tic_config = await self.client.async_get_tic_config()
                if self.loggers:
                    self._logger_states = await self.client.async_get_logger_states()
                    # Tariffs only price counters: a device without one is not asked.
                    self._tariffs = await self.client.async_get_tariffs()
                if self._has_weather:
                    await self._async_read_weather()
                self._next_slow = now + LOGGERS_INTERVAL.total_seconds()
            ed3 = await self.client.async_get_ed3()
            tic = await self.client.async_get_tic() if self._tic_config else None
            x8r: tuple[X8RExtension, ...] = ()
            if self._has_x8r or slow:
                # A device without extension is only asked now and then whether it got one.
                x8r = await self.client.async_get_x8r()
                self._async_track_x8r(x8r)
            if now >= self._next_daily:
                # Last, once the device has answered: it is known to be reachable.
                await self._async_read_daily()
                self._next_daily = now + DAILY_INTERVAL.total_seconds()
            await self._async_read_memory(now)
        except EcoDevices3AuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except EcoDevices3ConnectionError as err:
            await self._async_look_for_device()
            raise UpdateFailed(translation_domain=DOMAIN, translation_key="cannot_connect") from err
        except EcoDevices3ResponseError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="invalid_response"
            ) from err
        return EcoDevices3Data(
            ed3=ed3,
            tic=tic,
            tic_config=self._tic_config,
            x8r=x8r,
            logger_states=self._logger_states,
            tariffs=self._tariffs,
            weather=self._weather,
            daily=self._daily,
            daily_failures=self._daily_failures,
            memory=self._memory,
        )

    @callback
    def _async_track_x8r(self, x8r: tuple[X8RExtension, ...]) -> None:
        """Note the extensions the device lists, and forget those it left out for long."""
        present = {extension.index for extension in x8r}
        for index in present:
            self._x8r_missing.pop(index, None)
        for index in self.x8r_known - present:
            self._x8r_missing[index] = self._x8r_missing.get(index, 0) + 1
            if self._x8r_missing[index] < X8R_GONE_AFTER:
                continue
            del self._x8r_missing[index]
            self.x8r_known.discard(index)
            self.x8r_with_switches.discard(index)
            registry = dr.async_get(self.hass)
            device = registry.async_get_device_by_identifier(
                (DOMAIN, f"{self._mac}_x8r_{index}"), self.config_entry.entry_id
            )
            if device is not None:
                _LOGGER.info("The X-8R %s is no longer on the device: removed", device.name)
                registry.async_remove_device(device.id)
        self.x8r_known |= present
        self._has_x8r = bool(self.x8r_known)

    @callback
    def async_remember_x8r(self) -> None:
        """Take over the extensions registered earlier, so that a removed one is noticed."""
        prefix = f"{self._mac}_x8r_"
        registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(registry, self.config_entry.entry_id):
            for domain, identifier in device.identifiers:
                if domain == DOMAIN and identifier.startswith(prefix):
                    self.x8r_known.add(int(identifier.removeprefix(prefix)))
        self._has_x8r = bool(self.x8r_known)

    def daily_loggers(self) -> tuple[LoggerConfig, ...]:
        """Return the counters whose totals of the day are read.

        Counters fed by the meter repeat its own indexes and unused ones stay
        at 0: asking the device for their history would load it for nothing.
        """
        return tuple(
            logger
            for logger in self.loggers
            if logger.unit is not None
            and logger.kind is not LoggerKind.TIC
            and (state := self._logger_states.get(logger.logger_id)) is not None
            and state.index
        )

    async def _async_read_weather(self) -> None:
        """Read the weather; a device without it, or with it turned off, is not asked again."""
        try:
            self._weather = await self.client.async_get_weather()
        except EcoDevices3ResponseError:
            # The route is not documented: another firmware may not have it.
            self._weather = None
        self._has_weather = self._weather is not None

    async def _async_read_memory(self, now: float) -> None:
        """Read now and then how full the tables of the device are.

        A device without the route is not asked again.
        """
        if not self._has_memory or now < self._next_memory:
            return
        try:
            self._memory = tuple(await self.client.async_get_memory()) or None
        except EcoDevices3ResponseError:
            # The route is not documented: another firmware may not have it.
            self._memory = None
        self._has_memory = self._memory is not None
        self._next_memory = (
            now + MEMORY_INTERVAL.total_seconds() + random.uniform(0, MEMORY_SPREAD.total_seconds())  # noqa: S311 - not a secret
        )

    async def _async_read_daily(self) -> None:
        """Read the totals of the day; a counter that fails keeps its last totals."""
        start: datetime = dt_util.start_of_local_day()
        loggers = self.daily_loggers()
        wanted = {logger.logger_id for logger in loggers}
        daily = {ident: totals for ident, totals in self._daily.items() if ident in wanted}
        for logger in loggers:
            try:
                quantity = await self.client.async_get_daily_log(logger.logger_id, start)
                cost = await self.client.async_get_daily_log(logger.logger_id, start, euros=True)
            except EcoDevices3ResponseError:
                # The history route of firmware 1.4.0 is not reliable: not a reason
                # to make every entity unavailable.
                self._daily_failures += 1
                continue
            except EcoDevices3ConnectionError:
                # The device stopped answering: the other counters are not asked.
                self._daily_failures += 1
                break
            daily[logger.logger_id] = DailyTotals(
                day=start.date(), quantity=quantity.total, cost=cost.total
            )
        self._daily = daily

    async def _async_look_for_device(self) -> None:
        """Search the network for a device that stopped answering, at most now and then.

        When it is found at another address, the entry is updated and reloaded.
        """
        now = self.hass.loop.time()
        if self._next_search > now:
            return
        self._next_search = now + SEARCH_INTERVAL.total_seconds()
        if await async_update_address(self.hass, self.config_entry):
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

"""Data update coordinator for the GCE EcoDevices 3 integration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import override

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    EcoDevices3AuthError,
    EcoDevices3Client,
    EcoDevices3ConnectionError,
    EcoDevices3ResponseError,
)
from .const import DOMAIN
from .models import Ed3Data, LoggerConfig, LoggerState, SystemInfo, TicConfig, TicData
from .scan import async_update_address

_LOGGER = logging.getLogger(__name__)

# The device refreshes its measurements about once per second and answers a
# request in a few tens of milliseconds on a local network. Five seconds keeps
# power readings useful for automations without loading its small web server.
UPDATE_INTERVAL = timedelta(seconds=5)
# Counters and diagnostics only move slowly: they are read less often than the measurements.
LOGGERS_INTERVAL = timedelta(seconds=30)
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
    logger_states: dict[int, LoggerState]
    """State of the counters, keyed by counter identifier."""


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
        )
        self.client = client
        self.system_info = system_info
        self._next_search = 0.0
        self.loggers: tuple[LoggerConfig, ...] = ()
        """Configuration of the counters, read when the entry is loaded."""
        self._loggers_known = False
        self._tic_config: TicConfig | None = None
        self._logger_states: dict[int, LoggerState] = {}
        self._next_slow = 0.0

    @override
    async def _async_update_data(self) -> EcoDevices3Data:
        """Read the device."""
        try:
            now = self.hass.loop.time()
            if now >= self._next_slow:
                if not self._loggers_known:
                    # The list of counters does not change while running: read once.
                    self.loggers = await self.client.async_get_loggers()
                    self._loggers_known = True
                self._tic_config = await self.client.async_get_tic_config()
                if self.loggers:
                    self._logger_states = await self.client.async_get_logger_states()
                self._next_slow = now + LOGGERS_INTERVAL.total_seconds()
            ed3 = await self.client.async_get_ed3()
            tic = await self.client.async_get_tic() if self._tic_config else None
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
            ed3=ed3, tic=tic, tic_config=self._tic_config, logger_states=self._logger_states
        )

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

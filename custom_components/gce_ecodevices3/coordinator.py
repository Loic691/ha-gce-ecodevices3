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
from .models import Ed3Data, SystemInfo
from .scan import async_update_address

_LOGGER = logging.getLogger(__name__)

# The device refreshes its measurements about once per second and answers a
# request in a few tens of milliseconds on a local network. Five seconds keeps
# power readings useful for automations without loading its small web server.
UPDATE_INTERVAL = timedelta(seconds=5)
# How often an unreachable device is searched for on the network.
SEARCH_INTERVAL = timedelta(minutes=5)

type EcoDevices3ConfigEntry = ConfigEntry[EcoDevices3Coordinator]


@dataclass(frozen=True, slots=True)
class EcoDevices3Data:
    """Everything read from the device during one update."""

    ed3: Ed3Data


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

    @override
    async def _async_update_data(self) -> EcoDevices3Data:
        """Read the device."""
        try:
            ed3 = await self.client.async_get_ed3()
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
        return EcoDevices3Data(ed3=ed3)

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

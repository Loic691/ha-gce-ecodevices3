"""Firmware of the GCE EcoDevices 3: the version installed and the latest one."""

from __future__ import annotations

from datetime import timedelta
from typing import override

from homeassistant.components.update import UpdateDeviceClass, UpdateEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import EcoDevices3ConfigEntry, EcoDevices3Coordinator
from .entity import EcoDevices3Entity
from .firmware import DOWNLOAD_PAGE, async_latest_firmware, normalized

# The list of firmwares is on a site of GCE, not on the device: it is read twice a day.
SCAN_INTERVAL = timedelta(hours=12)
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - part of the platform signature
    entry: EcoDevices3ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the firmware entity of the device."""
    async_add_entities([FirmwareUpdate(entry.runtime_data)])


class FirmwareUpdate(EcoDevices3Entity, UpdateEntity):
    """Tell when GCE publishes a firmware newer than the one installed.

    The device cannot tell it: like its web interface, the entity reads the list
    of files of the GCE download site. Nothing is installed from Home Assistant:
    an update of this device takes several files and is done by hand.
    """

    _attr_translation_key = "firmware"
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_release_url = DOWNLOAD_PAGE

    def __init__(self, coordinator: EcoDevices3Coordinator) -> None:
        """Initialize the firmware entity."""
        super().__init__(coordinator, "firmware")
        self._attr_installed_version = normalized(coordinator.system_info.firmware_version)

    @property
    @override
    def should_poll(self) -> bool:
        """Return that the entity asks the site of GCE itself; the coordinator reads the device."""
        return True

    @override
    async def async_added_to_hass(self) -> None:
        """Ask GCE once the entity is there, without holding the loading of the entry."""
        await super().async_added_to_hass()
        self.async_schedule_update_ha_state(force_refresh=True)

    @override
    async def async_update(self) -> None:
        """Read the latest version; the last one known is kept when the site does not answer."""
        latest = await async_latest_firmware(async_get_clientsession(self.hass))
        if latest is not None:
            self._attr_latest_version = latest

"""Base entity for the GCE EcoDevices 3 integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo, format_mac
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_NAME, DOMAIN, MANUFACTURER, MODEL
from .coordinator import EcoDevices3Coordinator


class EcoDevices3Entity(CoordinatorEntity[EcoDevices3Coordinator]):
    """An entity of the single device created for one EcoDevices 3."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: EcoDevices3Coordinator, key: str) -> None:
        """Initialize the entity; ``key`` is unique within the device."""
        super().__init__(coordinator)
        info = coordinator.system_info
        mac = format_mac(info.mac)
        self._attr_unique_id = f"{mac}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, mac)},
            connections={(CONNECTION_NETWORK_MAC, mac)},
            name=info.host_name or DEFAULT_NAME,
            manufacturer=MANUFACTURER,
            model=MODEL,
            sw_version=info.firmware_version,
            configuration_url=coordinator.client.base_url,
        )

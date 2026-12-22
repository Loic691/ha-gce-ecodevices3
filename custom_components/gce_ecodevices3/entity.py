"""Base entity for the GCE EcoDevices 3 integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo, format_mac
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, X8R_MODEL, X8R_PAGE
from .coordinator import EcoDevices3Coordinator
from .models import X8RExtension


class EcoDevices3Entity(CoordinatorEntity[EcoDevices3Coordinator]):
    """An entity of the EcoDevices 3, or of one of the extensions plugged into it."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EcoDevices3Coordinator,
        key: str,
        extension: X8RExtension | None = None,
    ) -> None:
        """Initialize the entity; ``key`` is unique within the EcoDevices 3.

        With ``extension`` the entity belongs to the device of that X-8R, which
        Home Assistant shows as connected through the EcoDevices 3.
        """
        super().__init__(coordinator)
        mac = format_mac(coordinator.system_info.mac)
        self._attr_unique_id = f"{mac}_{key}"
        if extension is None:
            self._attr_device_info = coordinator.device_info
            return
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{mac}_x8r_{extension.index}")},
            name=extension.name or f"{X8R_MODEL} {extension.index + 1}",
            manufacturer=MANUFACTURER,
            model=X8R_MODEL,
            serial_number=extension.code,
            # The extension has no interface of its own: its page on the EcoDevices 3.
            configuration_url=f"{coordinator.client.base_url}{X8R_PAGE}",
            via_device_id=coordinator.device_id,
        )

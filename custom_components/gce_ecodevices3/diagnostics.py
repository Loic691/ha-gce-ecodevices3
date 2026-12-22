"""Diagnostics of the GCE EcoDevices 3 integration."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Final

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant

from .coordinator import EcoDevices3ConfigEntry

# The key opens the device and the webhook identifier is a secret of its own; the
# address, the MAC, the extension codes and the identifiers of the electricity
# meter tell where and whose the installation is.
TO_REDACT: Final = {
    CONF_API_KEY,
    CONF_HOST,
    CONF_WEBHOOK_ID,
    "unique_id",
    "mac",
    "code",
    "ADSC",
    "ADCO",
    "PRM",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,  # noqa: ARG001 - part of the platform signature
    entry: EcoDevices3ConfigEntry,
) -> dict[str, Any]:
    """Return what the integration knows about one device, without anything private."""
    coordinator = entry.runtime_data
    data = coordinator.data
    return async_redact_data(
        {
            "entry": entry.as_dict(),
            "system_info": asdict(coordinator.system_info),
            "loggers": [asdict(logger) for logger in coordinator.loggers],
            "ed3": asdict(data.ed3),
            "tic_config": None if data.tic_config is None else asdict(data.tic_config),
            "tic": None if data.tic is None else asdict(data.tic),
            "x8r": [asdict(extension) for extension in data.x8r],
            "logger_states": [asdict(state) for state in data.logger_states.values()],
            "tariffs": [asdict(tariff) for tariff in data.tariffs.values()],
            "weather": asdict(data.weather) if data.weather else None,
            "daily": {str(ident): asdict(totals) for ident, totals in data.daily.items()},
            "daily_failures": data.daily_failures,
            # How full the tables of the device are, and the ones it marks corrupted.
            "memory": None if data.memory is None else list(data.memory),
        },
        TO_REDACT,
    )

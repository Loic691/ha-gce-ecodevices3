"""Helpers shared by the tests that need Home Assistant (Linux only)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PORT
from pytest_homeassistant.common import MockConfigEntry

from custom_components.gce_ecodevices3.const import DOMAIN
from custom_components.gce_ecodevices3.models import SystemInfo

MAC = "00:04:a3:00:00:01"
OTHER_MAC = "00:04:a3:00:00:02"
USER_INPUT = {CONF_HOST: "192.0.2.10", CONF_PORT: 80, CONF_API_KEY: "test-api-key"}


def system_info(mac: str = MAC) -> SystemInfo:
    """Return the identity of a fake device."""
    return SystemInfo(
        mac=mac,
        product_name="ECODEVICES3",
        family="X-Devices",
        host_name="ECODEVICES3",
        firmware_version="1.4.0",
        compiled="Dec  4 2026 14:50:48",
    )


@contextmanager
def patch_system_info(result: SystemInfo | Exception | None = None) -> Iterator[AsyncMock]:
    """Make every client answer ``result`` when asked for the device identity."""
    outcome = system_info() if result is None else result
    with patch(
        "custom_components.gce_ecodevices3.api.EcoDevices3Client.async_get_system_info",
        new_callable=AsyncMock,
    ) as mock:
        if isinstance(outcome, Exception):
            mock.side_effect = outcome
        else:
            mock.return_value = outcome
        yield mock


def mock_entry() -> MockConfigEntry:
    """Return a config entry for the fake device."""
    return MockConfigEntry(domain=DOMAIN, title="ECODEVICES3", unique_id=MAC, data=dict(USER_INPUT))

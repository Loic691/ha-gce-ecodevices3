"""Helpers shared by the tests that need Home Assistant (Linux only)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import json
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PORT
from pytest_homeassistant.common import MockConfigEntry

from custom_components.gce_ecodevices3.const import DOMAIN
from custom_components.gce_ecodevices3.discovery import DiscoveredDevice
from custom_components.gce_ecodevices3.models import SystemInfo

from .conftest import load_fixture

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


def ed3_payload() -> dict[str, Any]:
    """Return the captured answer of the main device object."""
    payload: dict[str, Any] = json.loads(load_fixture("ed3.json"))
    return payload


@contextmanager
def patch_system_info(
    result: SystemInfo | Exception | None = None,
    *,
    ed3: dict[str, Any] | Exception | None = None,
) -> Iterator[AsyncMock]:
    """Stand in for the device.

    ``result`` is what every client answers when asked for the device identity,
    ``ed3`` the raw answer (or the failure) of the main device object.
    """
    outcome = system_info() if result is None else result
    state: dict[str, Any] | Exception = ed3_payload() if ed3 is None else ed3

    async def request(_client: Any, path: str, *_args: Any, **_kwargs: Any) -> Any:
        assert path == "/api/object/ed3/0"
        if isinstance(state, Exception):
            raise state
        return state

    with (
        patch("custom_components.gce_ecodevices3.api.EcoDevices3Client._request", request),
        patch(
            "custom_components.gce_ecodevices3.api.EcoDevices3Client.async_get_system_info",
            new_callable=AsyncMock,
        ) as mock,
    ):
        if isinstance(outcome, Exception):
            mock.side_effect = outcome
        else:
            mock.return_value = outcome
        yield mock


def mock_entry() -> MockConfigEntry:
    """Return a config entry for the fake device."""
    return MockConfigEntry(domain=DOMAIN, title="ECODEVICES3", unique_id=MAC, data=dict(USER_INPUT))


def found(host: str = "192.0.2.10", mac: str = MAC, port: int = 80) -> DiscoveredDevice:
    """Return a device as the network search reports it."""
    return DiscoveredDevice(host=host, mac=mac, port=port, host_name="ECODEVICES3")

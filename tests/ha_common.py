"""Helpers shared by the tests that need Home Assistant (Linux only)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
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


ED3_PATH = "/api/object/ed3/0"
TIC_PATH = "/api/object/tic/0"
TIC_CONFIG_PATH = "/api/object/tic"
LOGGERS_PATH = "/api/object/core_logger"
LOGGER_STATES = (LOGGERS_PATH, "filter_state")
X8R_PATH = "/api/ebx/x8r"
TARIFFS_PATH = "/api/object/tarif"
WEATHER_PATH = "/api/plugin/weather"
# Totals of the day answered for every counter, unless a test says otherwise.
DAILY_QUANTITY = 3.5
DAILY_COST = 0.42


def daily_path(position: int) -> tuple[str, str]:
    """Return the route of the history of one counter."""
    return (f"{LOGGERS_PATH}/{851968 + position}", "filter_logs")


MEMORY_PATH = "/api/system/globalUsage"
_FIXTURES: dict[str | tuple[str, str], str] = {
    ED3_PATH: "ed3.json",
    TIC_PATH: "tic_state.json",
    TIC_CONFIG_PATH: "tic_config.json",
    LOGGERS_PATH: "loggers_config.json",
    LOGGER_STATES: "loggers_state.json",
    X8R_PATH: "x8r.json",
    TARIFFS_PATH: "tariffs.json",
    WEATHER_PATH: "weather.json",
    MEMORY_PATH: "memory.json",
}


def payload_of(route: str | tuple[str, str]) -> Any:
    """Return the captured answer of a route of the device."""
    return json.loads(load_fixture(_FIXTURES[route]))


def ed3_payload() -> dict[str, Any]:
    """Return the captured answer of the main device object."""
    payload: dict[str, Any] = payload_of(ED3_PATH)
    return payload


@contextmanager
def patch_system_info(
    result: SystemInfo | Exception | None = None,
    *,
    ed3: dict[str, Any] | Exception | None = None,
    routes: Mapping[str | tuple[str, str], Any] | None = None,
) -> Iterator[AsyncMock]:
    """Stand in for the device.

    ``result`` is what every client answers when asked for the device identity,
    ``ed3`` the raw answer (or the failure) of the main device object, ``routes``
    the raw answer (or the failure) of any other route; captures are the default.
    Relay commands are accepted and listed in ``commands`` of the returned mock.
    """
    outcome = system_info() if result is None else result
    answers: dict[str | tuple[str, str], Any] = {route: payload_of(route) for route in _FIXTURES}
    if ed3 is not None:
        answers[ED3_PATH] = ed3
    answers.update(routes or {})

    async def request(
        _client: Any, path: str, params: Mapping[str, str] | None = None, **_kwargs: Any
    ) -> Any:
        if "/SetO" in path and path not in answers:
            mock.commands.append(path)
            return None
        option = (params or {}).get("option", "")
        if option == "filter_logs" and (path, option) not in answers:
            euros = (params or {}).get("unite") == "euro"
            return [{"total_periode_log": DAILY_COST if euros else DAILY_QUANTITY}]
        answer = answers[(path, option)] if (path, option) in answers else answers[path]
        if isinstance(answer, Exception):
            raise answer
        return answer

    with (
        patch("custom_components.gce_ecodevices3.api.EcoDevices3Client._request", request),
        patch(
            "custom_components.gce_ecodevices3.api.EcoDevices3Client.async_get_system_info",
            new_callable=AsyncMock,
        ) as mock,
    ):
        mock.commands = []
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

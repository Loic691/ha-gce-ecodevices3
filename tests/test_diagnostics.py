"""Tests of the diagnostics."""

from __future__ import annotations

import json

from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant

from custom_components.gce_ecodevices3.diagnostics import async_get_config_entry_diagnostics

from .ha_common import (
    MAC,
    TIC_CONFIG_PATH,
    TIC_PATH,
    USER_INPUT,
    X8R_PATH,
    payload_of,
)
from .test_sensor import setup

REDACTED = "**REDACTED**"


async def test_diagnostics_hide_what_is_private(hass: HomeAssistant) -> None:
    """The key, the address, the MAC and the meter identifiers never leave."""
    tic = payload_of(TIC_PATH)
    tic["PRM"] = "12345678901234"
    tic["ADSC"] = "021900000001"
    entry = await setup(hass, routes={TIC_PATH: tic})

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    text = json.dumps(diagnostics, default=str)
    for private in (
        str(USER_INPUT[CONF_API_KEY]),
        MAC,
        "192.0.2.10",
        "12345678901234",
        "021900000001",
    ):
        assert private not in text
    assert diagnostics["entry"]["data"]["api_key"] == REDACTED
    assert diagnostics["entry"]["data"]["host"] == REDACTED
    assert diagnostics["system_info"]["mac"] == REDACTED
    assert diagnostics["tic"]["values"]["PRM"] == REDACTED
    assert diagnostics["x8r"][0]["code"] == REDACTED
    # What helps to understand a problem stays readable.
    assert diagnostics["system_info"]["firmware_version"]
    assert diagnostics["tic"]["values"]["EAST"] == tic["EAST"]
    assert len(diagnostics["ed3"]["tores"]) == 8
    assert len(diagnostics["loggers"]) == len(diagnostics["logger_states"]) == 21
    assert len(diagnostics["tariffs"]) == 14
    assert len(diagnostics["daily"]) == 9
    assert diagnostics["daily_failures"] == 0
    assert diagnostics["weather"]["temperature"] == 4.0
    assert "48.8566" not in text
    # How full the tables of the device are, and the ones it marks corrupted.
    assert diagnostics["memory"] == [
        {"table": "REGLES", "used": 18, "capacity": 128, "corrupted": False, "to_upgrade": True},
        {"table": "SCENES", "used": 4, "capacity": 32, "corrupted": True, "to_upgrade": None},
        {"table": "VARIABLES", "used": 0, "capacity": 80, "corrupted": False, "to_upgrade": None},
    ]


async def test_diagnostics_of_a_bare_device(hass: HomeAssistant) -> None:
    """A device without teleinformation or extension is described as such."""
    entry = await setup(
        hass,
        routes={TIC_CONFIG_PATH: [], TIC_PATH: AssertionError("not asked"), X8R_PATH: []},
    )
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["tic_config"] is None
    assert diagnostics["tic"] is None
    assert diagnostics["x8r"] == []

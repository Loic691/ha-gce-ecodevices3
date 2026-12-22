"""Tests of the binary sensors of the pulse inputs."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.gce_ecodevices3.const import DOMAIN
from custom_components.gce_ecodevices3.coordinator import UPDATE_INTERVAL

from .ha_common import ED3_PATH, MAC, mock_entry, patch_system_info, payload_of


async def setup(hass: HomeAssistant) -> None:
    """Load the integration against the fake device."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def refresh(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, payload: dict[str, Any]
) -> None:
    """Let one polling interval pass against the fake device."""
    with patch_system_info(ed3=payload):
        freezer.tick(UPDATE_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


def state_of(hass: HomeAssistant, number: int) -> str:
    """Return the state of the binary sensor of one input."""
    found = er.async_get(hass).async_get_entity_id(
        "binary_sensor", DOMAIN, f"{MAC}_pulse_{number}_state"
    )
    assert found is not None, number
    state = hass.states.get(found)
    assert state is not None
    return state.state


async def test_inputs_are_created(hass: HomeAssistant) -> None:
    """Every pulse input is a binary sensor named after the input."""
    await setup(hass)
    registry = er.async_get(hass)
    inputs = [entity for entity in registry.entities.values() if entity.domain == "binary_sensor"]
    assert len(inputs) == 4
    assert [state_of(hass, number) for number in range(1, 5)] == [STATE_OFF] * 4
    named = hass.states.get("binary_sensor.ecodevices3_eau_input")
    assert named is not None
    assert named.attributes["friendly_name"] == "ECODEVICES3 Eau input"
    assert "device_class" not in named.attributes


async def test_input_follows_the_device(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """The state shown is the one the device reports."""
    await setup(hass)
    payload = payload_of(ED3_PATH)
    payload["Pulse_state"] = [False, True, False, False]
    await refresh(hass, freezer, payload)
    assert [state_of(hass, number) for number in range(1, 5)] == [
        STATE_OFF,
        STATE_ON,
        STATE_OFF,
        STATE_OFF,
    ]

    # A state the device did not send is unknown.
    payload["Pulse_state"] = [False]
    await refresh(hass, freezer, payload)
    assert state_of(hass, 1) == STATE_OFF
    assert state_of(hass, 2) == STATE_UNKNOWN

    # An input the device no longer reports is unavailable.
    payload["PulseName"] = ["Eau"]
    payload["Pulse_state"] = [False]
    payload["Pulse_inst"] = [0]
    await refresh(hass, freezer, payload)
    assert state_of(hass, 1) == STATE_OFF
    assert state_of(hass, 2) == STATE_UNAVAILABLE

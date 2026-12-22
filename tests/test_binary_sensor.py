"""Tests of the binary sensors of the pulse inputs."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.gce_ecodevices3.api import EcoDevices3ResponseError
from custom_components.gce_ecodevices3.const import DOMAIN
from custom_components.gce_ecodevices3.coordinator import UPDATE_INTERVAL

from .ha_common import ED3_PATH, MAC, MEMORY_PATH, mock_entry, patch_system_info, payload_of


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
    assert len(inputs) == 5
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


def memory_state(hass: HomeAssistant) -> Any:
    """Return the state of the binary sensor of the memory, if it exists."""
    found = er.async_get(hass).async_get_entity_id(
        "binary_sensor", DOMAIN, f"{MAC}_memory_corrupted"
    )
    return hass.states.get(found) if found else None


async def test_memory_corrupted(hass: HomeAssistant) -> None:
    """A table the device marks corrupted turns the problem sensor on, and is named."""
    await setup(hass)
    state = memory_state(hass)
    assert state is not None
    assert (state.state, state.attributes["tables"]) == (STATE_ON, ["SCENES"])
    assert state.attributes["to_upgrade"] == ["REGLES"]
    assert state.attributes["device_class"] == "problem"


async def test_memory_sound(hass: HomeAssistant) -> None:
    """With no table marked, the sensor is off."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    tables = [{"name": "SCENES", "used": 4, "capacity": 32, "bCorrupted": False}]
    with patch_system_info(routes={MEMORY_PATH: tables}):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    state = memory_state(hass)
    assert state is not None
    assert (state.state, state.attributes["tables"]) == (STATE_OFF, [])


async def test_device_without_memory_route(hass: HomeAssistant) -> None:
    """A firmware that does not say how its memory is gets no sensor for it."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info(routes={MEMORY_PATH: EcoDevices3ResponseError("x")}):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert memory_state(hass) is None
    assert entry.runtime_data.data.memory is None


async def test_memory_is_read_again_about_once_an_hour(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """The memory is not read at every update, only once the hour has passed."""
    await setup(hass)
    sound = [{"name": "SCENES", "used": 4, "capacity": 32, "bCorrupted": False}]

    with patch_system_info(routes={MEMORY_PATH: sound}):
        freezer.tick(UPDATE_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert memory_state(hass).state == STATE_ON

        freezer.tick(timedelta(hours=1, minutes=11))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert memory_state(hass).state == STATE_OFF

"""Tests of the webhook a push of the device calls for an immediate reading."""

from __future__ import annotations

import logging

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import CONF_WEBHOOK_ID, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.gce_ecodevices3.const import DOMAIN
from custom_components.gce_ecodevices3.coordinator import PUSH_COOLDOWN

from .ha_common import ED3_PATH, MAC, mock_entry, patch_system_info, payload_of


def state_of(hass: HomeAssistant) -> str:
    """Return the state of the second pulse input."""
    found = er.async_get(hass).async_get_entity_id("binary_sensor", DOMAIN, f"{MAC}_pulse_2_state")
    assert found is not None
    state = hass.states.get(found)
    assert state is not None
    return state.state


@pytest.mark.parametrize("method", ["GET", "POST", "PUT"])
async def test_push_reads_the_device_at_once(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    method: str,
) -> None:
    """A call of the webhook shows a change without waiting for the next reading."""
    caplog.set_level(logging.DEBUG, logger="custom_components.gce_ecodevices3")
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert state_of(hass) == STATE_OFF
    # The identifier is created by the integration and kept with the entry.
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    assert len(webhook_id) == 64

    client = await hass_client_no_auth()
    payload = payload_of(ED3_PATH)
    payload["Pulse_state"] = [False, True, False, False]
    with patch_system_info(ed3=payload):
        response = await client.request(method, f"/api/webhook/{webhook_id}?relay=on")
        await hass.async_block_till_done()
    assert response.status == 200
    assert state_of(hass) == STATE_ON
    # The call is written to the debug log with its parameters, never with the identifier.
    written = [
        record.getMessage()
        for record in caplog.records
        if record.name == "custom_components.gce_ecodevices3"
    ]
    assert any(f"{method} with {{'relay': 'on'}}" in line for line in written)
    assert not any(webhook_id in line for line in written)

    # A second change shortly after is seen at once too.
    freezer.tick(PUSH_COOLDOWN + 0.5)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    with patch_system_info():
        await client.request(method, f"/api/webhook/{webhook_id}")
        await hass.async_block_till_done()
    assert state_of(hass) == STATE_OFF

    # The identifier survives a reload, and an unloaded entry no longer listens.
    with patch_system_info():
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.data[CONF_WEBHOOK_ID] == webhook_id
    assert await hass.config_entries.async_unload(entry.entry_id)
    with patch_system_info(ed3=AssertionError("not asked")):
        await client.request(method, f"/api/webhook/{webhook_id}")
        await hass.async_block_till_done()


def entity_state(hass: HomeAssistant, domain: str, key: str) -> str:
    """Return the state of an entity of the fake device."""
    found = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{MAC}_{key}")
    assert found is not None
    state = hass.states.get(found)
    assert state is not None
    return state.state


async def test_pushed_states_are_shown_at_once(hass: HomeAssistant) -> None:
    """The states a push carries are shown before the device is read again."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator = entry.runtime_data
    before = coordinator.data

    # Nothing usable: nothing changes, not even the data object.
    coordinator.async_apply_push({"test": "x", "pw": "-13.01", "r9": "ON", "r1": "OFF"})
    assert coordinator.data is before

    coordinator.async_apply_push({"r1": "ON", "p2": "on", "x0r3": "ON", "p1": "maybe"})
    await hass.async_block_till_done()
    assert entity_state(hass, "switch", "relay_1") == STATE_ON
    assert entity_state(hass, "switch", "relay_2") == STATE_OFF
    assert entity_state(hass, "binary_sensor", "pulse_2_state") == STATE_ON
    assert entity_state(hass, "switch", "x8r_0_relay_3") == STATE_ON
    assert entity_state(hass, "switch", "x8r_0_relay_4") == STATE_OFF

    coordinator.async_apply_push({"r1": "OFF"})
    await hass.async_block_till_done()
    assert entity_state(hass, "switch", "relay_1") == STATE_OFF
    assert entity_state(hass, "binary_sensor", "pulse_2_state") == STATE_ON


async def test_listed_states_follow_the_lines_ticked(hass: HomeAssistant) -> None:
    """The push set by the integration lists the states in the order of the lines ticked."""
    entry = MockConfigEntry(
        domain=mock_entry().domain,
        unique_id=mock_entry().unique_id,
        data=dict(mock_entry().data),
        options={
            "pushes": {
                "7": {"relays": ["2"], "pulses": ["2"], "x8r_relays": ["4259840:3"]},
                "8": {"relays": ["1"]},
            }
        },
    )
    entry.add_to_hass(hass)
    with patch_system_info():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator = entry.runtime_data
    before = coordinator.data

    # A list of another length comes from another choice: nothing changes.
    coordinator.async_apply_push({"push": "7", "s": "ON,ON"})
    assert coordinator.data is before

    coordinator.async_apply_push({"push": "7", "s": "ON,OFF,ON"})
    await hass.async_block_till_done()
    assert entity_state(hass, "switch", "relay_1") == STATE_OFF
    assert entity_state(hass, "switch", "relay_2") == STATE_ON
    assert entity_state(hass, "binary_sensor", "pulse_2_state") == STATE_OFF
    assert entity_state(hass, "switch", "x8r_0_relay_3") == STATE_ON

    # Each push speaks for its own lines only.
    coordinator.async_apply_push({"push": "8", "s": "ON"})
    await hass.async_block_till_done()
    assert entity_state(hass, "switch", "relay_1") == STATE_ON
    assert entity_state(hass, "switch", "relay_2") == STATE_ON


async def test_push_is_confirmed_by_the_device(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """A state the device does not confirm does not last."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        client = await hass_client_no_auth()
        response = await client.get(f"/api/webhook/{entry.data[CONF_WEBHOOK_ID]}?p2=ON")
        await hass.async_block_till_done()

    assert response.status == 200
    assert state_of(hass) == STATE_OFF

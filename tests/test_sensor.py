"""Tests of the sensors."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import CONF_HOST, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.gce_ecodevices3.api import (
    EcoDevices3AuthError,
    EcoDevices3ConnectionError,
    EcoDevices3Error,
    EcoDevices3ResponseError,
)
from custom_components.gce_ecodevices3.const import DOMAIN
from custom_components.gce_ecodevices3.coordinator import UPDATE_INTERVAL
from custom_components.gce_ecodevices3.discovery import DiscoveredDevice

from .ha_common import MAC, ed3_payload, found, mock_entry, patch_system_info

TORE_ARRAYS = (
    "ToreName",
    "ConsoTore",
    "ID_Logger_tore",
    "ID_Logger_tore_neg",
    "irms",
    "puissance",
    "puissanceApp",
    "cosphi",
    "conso",
)


async def setup(hass: HomeAssistant, payload: dict[str, Any] | None = None) -> MockConfigEntry:
    """Load the integration against the fake device."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info(ed3=payload):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def entity_id(hass: HomeAssistant, key: str) -> str:
    """Return the entity created for a key of the device."""
    found = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{MAC}_{key}")
    assert found is not None, key
    return found


async def refresh(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    payload: dict[str, Any] | Exception | None = None,
) -> None:
    """Let one polling interval pass against the fake device."""
    with patch_system_info(ed3=payload):
        freezer.tick(UPDATE_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


async def test_single_device(hass: HomeAssistant) -> None:
    """Every entity belongs to one device described from what the device says."""
    entry = await setup(hass)
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert len(devices) == 1
    device = devices[0]
    assert device.identifiers == {(DOMAIN, MAC)}
    assert device.connections == {(dr.CONNECTION_NETWORK_MAC, MAC)}
    assert device.name == "ECODEVICES3"
    assert device.manufacturer == "GCE Electronics"
    assert device.model == "EcoDevices 3"
    assert device.sw_version == "1.4.0"
    assert device.configuration_url == "http://192.0.2.10"

    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert len(entities) == 2 + 8 * 4
    assert {entity.device_id for entity in entities} == {device.id}


async def test_default_sensors(hass: HomeAssistant) -> None:
    """Voltage, power and current are created with the names set in the device."""
    await setup(hass)

    voltage = hass.states.get(entity_id(hass, "voltage"))
    assert voltage is not None
    assert float(voltage.state) == pytest.approx(228.5745)
    assert voltage.attributes["unit_of_measurement"] == "V"
    assert voltage.attributes["device_class"] == "voltage"

    power = hass.states.get(entity_id(hass, "tore_1_power"))
    assert power is not None
    assert float(power.state) == 564
    assert power.attributes["unit_of_measurement"] == "W"
    assert power.attributes["state_class"] == "measurement"
    assert power.attributes["friendly_name"] == "ECODEVICES3 Tore 1 power"

    current = hass.states.get(entity_id(hass, "tore_1_current"))
    assert current is not None
    assert float(current.state) == pytest.approx(3.729)
    assert current.attributes["unit_of_measurement"] == "A"


async def test_secondary_sensors_are_disabled_by_default(hass: HomeAssistant) -> None:
    """Power factors and apparent powers exist but stay disabled."""
    await setup(hass)
    registry = er.async_get(hass)
    for key in ("power_factor", "tore_1_apparent_power", "tore_1_power_factor"):
        entity = registry.async_get(entity_id(hass, key))
        assert entity is not None
        assert entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    enabled = registry.async_get(entity_id(hass, "tore_1_power"))
    assert enabled is not None
    assert enabled.disabled_by is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_secondary_sensors(hass: HomeAssistant) -> None:
    """Once enabled, the secondary sensors report the device values."""
    await setup(hass)
    expected = {
        "power_factor": (66.6927, "%"),
        "tore_1_apparent_power": (852, "VA"),
        "tore_1_power_factor": (66.6927, "%"),
    }
    for key, (value, unit) in expected.items():
        state = hass.states.get(entity_id(hass, key))
        assert state is not None
        assert float(state.state) == pytest.approx(value)
        assert state.attributes["unit_of_measurement"] == unit


async def test_input_without_rating_or_name(hass: HomeAssistant) -> None:
    """An input without clamp rating is disabled; a missing name gets a default."""
    payload = ed3_payload()
    payload["ConsoTore"][1] = 0
    payload["ToreName"][2] = ""
    await setup(hass, payload)
    registry = er.async_get(hass)
    unused = registry.async_get(entity_id(hass, "tore_2_power"))
    assert unused is not None
    assert unused.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    unnamed = hass.states.get(entity_id(hass, "tore_3_power"))
    assert unnamed is not None
    assert unnamed.attributes["friendly_name"] == "ECODEVICES3 Tore 3 power"


async def test_missing_value_is_unknown_not_zero(hass: HomeAssistant) -> None:
    """A value the device did not send properly is never shown as 0."""
    payload = ed3_payload()
    payload["puissance"][0] = "n/a"
    del payload["urms"]
    await setup(hass, payload)
    for key in ("tore_1_power", "voltage"):
        state = hass.states.get(entity_id(hass, key))
        assert state is not None
        assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize("error", [EcoDevices3ConnectionError("x"), EcoDevices3ResponseError("x")])
async def test_unavailable_then_back(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, error: EcoDevices3Error
) -> None:
    """Entities are unavailable while the device cannot be read, then recover."""
    await setup(hass)
    power = entity_id(hass, "tore_1_power")

    await refresh(hass, freezer, error)
    state = hass.states.get(power)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    payload = ed3_payload()
    payload["puissance"][0] = "-120"
    await refresh(hass, freezer, payload)
    state = hass.states.get(power)
    assert state is not None
    assert float(state.state) == -120


async def test_input_no_longer_reported(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """An input the device stops reporting becomes unavailable."""
    await setup(hass)
    payload = ed3_payload()
    for key in TORE_ARRAYS:
        if key in payload:
            payload[key] = payload[key][:1]
    await refresh(hass, freezer, payload)

    first = hass.states.get(entity_id(hass, "tore_1_power"))
    assert first is not None
    assert float(first.state) == 564
    second = hass.states.get(entity_id(hass, "tore_2_power"))
    assert second is not None
    assert second.state == STATE_UNAVAILABLE


async def test_refused_key_during_update_starts_reauth(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A key refused while running asks the user for a new one."""
    await setup(hass)
    await refresh(hass, freezer, EcoDevices3AuthError("x"))
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_running_device_that_moves_is_followed(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, discovered: list[DiscoveredDevice]
) -> None:
    """A device that stops answering is searched for, then reloaded at its new address."""
    entry = await setup(hass)
    power = entity_id(hass, "tore_1_power")

    # First failure: searched, not found. Second one: no new search so soon.
    await refresh(hass, freezer, EcoDevices3ConnectionError("x"))
    discovered.append(found(host="192.0.2.77"))
    await refresh(hass, freezer, EcoDevices3ConnectionError("x"))
    assert entry.data[CONF_HOST] == "192.0.2.10"

    freezer.tick(timedelta(minutes=5))
    with patch_system_info(ed3=EcoDevices3ConnectionError("x")):
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert entry.data[CONF_HOST] == "192.0.2.77"

    with patch_system_info():
        await hass.async_block_till_done(wait_background_tasks=True)
        await refresh(hass, freezer)
    state = hass.states.get(power)
    assert state is not None
    assert float(state.state) == 564

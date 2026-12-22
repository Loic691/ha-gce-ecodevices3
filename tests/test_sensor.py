"""Tests of the sensors."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import CONF_HOST, STATE_UNAVAILABLE, STATE_UNKNOWN, EntityCategory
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
from custom_components.gce_ecodevices3.coordinator import (
    DAILY_INTERVAL,
    LOGGERS_INTERVAL,
    UPDATE_INTERVAL,
)
from custom_components.gce_ecodevices3.discovery import DiscoveredDevice

from .ha_common import (
    DAILY_COST,
    DAILY_QUANTITY,
    ED3_PATH,
    LOGGER_STATES,
    LOGGERS_PATH,
    MAC,
    TARIFFS_PATH,
    TIC_CONFIG_PATH,
    TIC_PATH,
    WEATHER_PATH,
    X8R_PATH,
    daily_path,
    ed3_payload,
    found,
    mock_entry,
    patch_system_info,
    payload_of,
)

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


# Relays of the device and of its extension, created by the switch platform.
SWITCHES = 2 + 8


async def setup(
    hass: HomeAssistant,
    payload: dict[str, Any] | None = None,
    routes: dict[str | tuple[str, str], Any] | None = None,
) -> MockConfigEntry:
    """Load the integration against the fake device."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info(ed3=payload, routes=routes):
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
    routes: dict[str | tuple[str, str], Any] | None = None,
    delay: timedelta = UPDATE_INTERVAL + timedelta(seconds=1),
) -> None:
    """Let one polling interval pass against the fake device."""
    with patch_system_info(ed3=payload, routes=routes):
        freezer.tick(delay)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


async def test_single_device(hass: HomeAssistant) -> None:
    """Sensors belong to one device described from what the device says."""
    entry = await setup(hass, routes={X8R_PATH: []})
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
    # 6 for the device, 4 per clamp input, 51 teleinformation labels, 21 counters, 1 water flow,
    # 4 pulse inputs
    assert len(entities) == 7 + 8 * 4 + 51 + 21 * 2 + 9 * 2 + 11 + 1 + 2 + 5 + 4 + 1 + 1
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


def disabled(hass: HomeAssistant, key: str) -> bool:
    """Tell whether the entity of a key is disabled."""
    entity = er.async_get(hass).async_get(entity_id(hass, key))
    assert entity is not None
    return entity.disabled_by is not None


async def test_tic_sensors(hass: HomeAssistant) -> None:
    """The labels of the meter become sensors with their unit."""
    await setup(hass)

    total = hass.states.get(entity_id(hass, "tic_east"))
    assert total is not None
    assert float(total.state) == pytest.approx(76218.208)
    assert total.attributes["unit_of_measurement"] == "kWh"
    assert total.attributes["state_class"] == "total_increasing"
    assert total.attributes["friendly_name"] == "ECODEVICES3 TIC EAST total consumption"

    index = hass.states.get(entity_id(hass, "tic_easf01"))
    assert index is not None
    assert float(index.state) == pytest.approx(29082.018)
    assert index.attributes["friendly_name"] == "ECODEVICES3 TIC EASF01 supplier index 1"

    power = hass.states.get(entity_id(hass, "tic_sinsts"))
    assert power is not None
    assert (power.state, power.attributes["unit_of_measurement"]) == ("869", "VA")

    tariff = hass.states.get(entity_id(hass, "tic_ltarf"))
    assert tariff is not None
    assert tariff.state == "HEURE  CREUSE"
    assert "unit_of_measurement" not in tariff.attributes

    # Unused indexes, distributor indexes and contract data exist but are disabled.
    assert not disabled(hass, "tic_easf06")
    assert disabled(hass, "tic_easf07")
    assert disabled(hass, "tic_easd01")
    assert disabled(hass, "tic_pref")
    assert not disabled(hass, "tic_eait")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_energy_index_is_never_zero(hass: HomeAssistant) -> None:
    """An index at 0 or sent as text is unknown, so statistics are never reset."""
    tic = payload_of(TIC_PATH)
    tic["EAST"] = 0
    tic["EASF01"] = "n/a"
    await setup(hass, routes={TIC_PATH: tic})
    for key in ("tic_east", "tic_easf01", "tic_easf07", "logger_14_index"):
        state = hass.states.get(entity_id(hass, key))
        assert state is not None, key
        assert state.state == STATE_UNKNOWN, key
    injected = hass.states.get(entity_id(hass, "tic_sinsti"))
    assert injected is not None
    assert injected.state == "0"


async def test_device_without_tic(hass: HomeAssistant) -> None:
    """Without teleinformation input there is no meter sensor and no request for it."""
    entry = await setup(hass, routes={TIC_CONFIG_PATH: [], TIC_PATH: AssertionError("not asked")})
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{MAC}_tic_east") is None
    assert (
        len(er.async_entries_for_config_entry(registry, entry.entry_id))
        == 4 + 8 * 4 + 21 * 2 + 9 * 2 + 11 + 1 + 5 + 4 + 1 + 1 + SWITCHES
    )


async def test_historic_mode_tic(hass: HomeAssistant) -> None:
    """A meter in historic mode gives its own labels."""
    tic = {"_id": 1048576, "BASE": 1234567, "HCHC": 0, "PAPP": 450, "IINST": 2, "PTEC": "TH.."}
    await setup(hass, routes={TIC_PATH: tic})
    base = hass.states.get(entity_id(hass, "tic_base"))
    assert base is not None
    assert float(base.state) == pytest.approx(1234.567)
    assert base.attributes["friendly_name"] == "ECODEVICES3 TIC BASE index"
    assert disabled(hass, "tic_hchc")
    power = hass.states.get(entity_id(hass, "tic_papp"))
    assert power is not None
    assert power.state == "450"
    tariff = hass.states.get(entity_id(hass, "tic_ptec"))
    assert tariff is not None
    assert tariff.state == "TH.."


async def test_logger_sensors(hass: HomeAssistant) -> None:
    """Counters become energy or water indexes named after the device."""
    await setup(hass)

    energy = hass.states.get(entity_id(hass, "logger_11_index"))
    assert energy is not None
    assert float(energy.state) == pytest.approx(3745.569)
    assert energy.attributes["unit_of_measurement"] == "kWh"
    assert energy.attributes["device_class"] == "energy"
    assert energy.attributes["state_class"] == "total_increasing"
    assert energy.attributes["friendly_name"] == "ECODEVICES3 Tore 1 energy"

    water = hass.states.get(entity_id(hass, "logger_25_index"))
    assert water is not None
    assert float(water.state) == pytest.approx(64422)
    assert water.attributes["unit_of_measurement"] == "L"
    assert water.attributes["device_class"] == "water"
    assert water.attributes["friendly_name"] == "ECODEVICES3 Eau volume"

    # Counters repeating the meter and counters still at 0 are disabled.
    assert disabled(hass, "logger_0_index")
    assert disabled(hass, "logger_14_index")
    assert not disabled(hass, "logger_19_index")


async def test_logger_costs(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """A counter with a tariff on the device reports its cost in euros."""
    states = payload_of(LOGGER_STATES)
    states[11]["indexprix"] = 264
    await setup(hass, routes={LOGGER_STATES: states})

    cost = hass.states.get(entity_id(hass, "logger_11_cost"))
    assert cost is not None
    assert float(cost.state) == pytest.approx(2.64)
    assert cost.attributes["unit_of_measurement"] == "EUR"
    assert cost.attributes["device_class"] == "monetary"
    assert cost.attributes["state_class"] == "total"
    assert cost.attributes["friendly_name"] == "ECODEVICES3 Tore 1 cost"
    # Without a tariff the cost stays at 0: the sensor exists but is disabled.
    assert disabled(hass, "logger_25_cost")

    states[11]["indexprix"] = None
    await refresh(hass, freezer, routes={LOGGER_STATES: states}, delay=LOGGERS_INTERVAL)
    cost = hass.states.get(entity_id(hass, "logger_11_cost"))
    assert cost is not None
    assert cost.state == STATE_UNKNOWN

    del states[11]
    await refresh(hass, freezer, routes={LOGGER_STATES: states}, delay=LOGGERS_INTERVAL)
    cost = hass.states.get(entity_id(hass, "logger_11_cost"))
    assert cost is not None
    assert cost.state == STATE_UNKNOWN


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_daily_totals(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Counters in use report what they measured and cost since midnight."""
    await setup(hass)

    energy = hass.states.get(entity_id(hass, "logger_11_today"))
    assert energy is not None
    assert float(energy.state) == pytest.approx(DAILY_QUANTITY)
    assert energy.attributes["unit_of_measurement"] == "kWh"
    assert energy.attributes["device_class"] == "energy"
    assert energy.attributes["friendly_name"] == "ECODEVICES3 Tore 1 energy today"
    water = hass.states.get(entity_id(hass, "logger_25_today"))
    assert water is not None
    assert water.attributes["unit_of_measurement"] == "L"
    assert water.attributes["friendly_name"] == "ECODEVICES3 Eau volume today"
    cost = hass.states.get(entity_id(hass, "logger_11_cost_today"))
    assert cost is not None
    assert float(cost.state) == pytest.approx(DAILY_COST)
    assert cost.attributes["unit_of_measurement"] == "EUR"
    assert cost.attributes["state_class"] == "total"
    assert cost.attributes["last_reset"]
    failures = hass.states.get(entity_id(hass, "daily_failures"))
    assert failures is not None
    assert failures.state == "0"

    # Counters repeating the meter or still at 0 are not asked for their history.
    registry = er.async_get(hass)
    for key in ("logger_0_today", "logger_14_today", "logger_14_cost_today"):
        assert registry.async_get_entity_id("sensor", DOMAIN, f"{MAC}_{key}") is None

    # A faulty answer keeps the last totals and is counted; they are read every few minutes.
    broken: dict[str | tuple[str, str], Any] = {
        daily_path(11): EcoDevices3ResponseError("garbled"),
        daily_path(12): [{"total_periode_log": 9}],
    }
    await refresh(hass, freezer, routes=broken)
    energy = hass.states.get(entity_id(hass, "logger_12_today"))
    assert energy is not None
    assert float(energy.state) == pytest.approx(DAILY_QUANTITY)
    await refresh(hass, freezer, routes=broken, delay=DAILY_INTERVAL)
    energy = hass.states.get(entity_id(hass, "logger_11_today"))
    assert energy is not None
    assert float(energy.state) == pytest.approx(DAILY_QUANTITY)
    energy = hass.states.get(entity_id(hass, "logger_12_today"))
    assert energy is not None
    assert float(energy.state) == 9
    failures = hass.states.get(entity_id(hass, "daily_failures"))
    assert failures is not None
    assert failures.state == "1"

    # A device that stops answering there is not asked for the other counters.
    await refresh(
        hass,
        freezer,
        routes={
            daily_path(11): EcoDevices3ConnectionError("down"),
            daily_path(12): AssertionError("not asked"),
        },
        delay=DAILY_INTERVAL,
    )
    failures = hass.states.get(entity_id(hass, "daily_failures"))
    assert failures is not None
    assert failures.state == "2"
    power = hass.states.get(entity_id(hass, "tore_1_power"))
    assert power is not None
    assert power.state != STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_daily_totals_of_a_past_day(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Totals read yesterday are not shown as those of today."""
    await setup(hass)
    await refresh(
        hass,
        freezer,
        routes={daily_path(11): EcoDevices3ResponseError("garbled")},
        delay=timedelta(days=1),
    )
    energy = hass.states.get(entity_id(hass, "logger_11_today"))
    assert energy is not None
    assert energy.state == STATE_UNKNOWN
    cost = hass.states.get(entity_id(hass, "logger_11_cost_today"))
    assert cost is not None
    assert cost.state == STATE_UNKNOWN


async def test_daily_cost_is_disabled_without_tariff(hass: HomeAssistant) -> None:
    """The cost of the day follows the cost sensor: disabled while nothing was ever charged."""
    states = payload_of(LOGGER_STATES)
    states[11]["indexprix"] = 264
    await setup(hass, routes={LOGGER_STATES: states})
    assert not disabled(hass, "logger_11_today")
    assert not disabled(hass, "logger_11_cost_today")
    assert disabled(hass, "logger_12_cost_today")
    assert disabled(hass, "daily_failures")


async def test_tariffs_are_disabled_by_default(hass: HomeAssistant) -> None:
    """Only tariffs per kWh get a sensor, and it starts disabled."""
    await setup(hass)
    assert disabled(hass, "tariff_2")
    registry = er.async_get(hass)
    # Tariffs whose unit the device does not state clearly get no sensor.
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{MAC}_tariff_0") is None
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{MAC}_tariff_12") is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_tariffs(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """A tariff per kWh is reported in euros."""
    tariffs = payload_of(TARIFFS_PATH)
    tariffs[3]["name"] = ""
    await setup(hass, routes={TARIFFS_PATH: tariffs})

    price = hass.states.get(entity_id(hass, "tariff_2"))
    assert price is not None
    assert float(price.state) == pytest.approx(0.1344)
    assert price.attributes["unit_of_measurement"] == "EUR/kWh"
    assert price.attributes["friendly_name"] == "ECODEVICES3 HC tariff"
    nameless = hass.states.get(entity_id(hass, "tariff_3"))
    assert nameless is not None
    assert nameless.attributes["friendly_name"] == "ECODEVICES3 4 tariff"

    tariffs[2]["value"] = None
    del tariffs[3]
    await refresh(hass, freezer, routes={TARIFFS_PATH: tariffs}, delay=LOGGERS_INTERVAL)
    for key in ("tariff_2", "tariff_3"):
        price = hass.states.get(entity_id(hass, key))
        assert price is not None
        assert price.state == STATE_UNKNOWN


async def test_loggers_without_unit_or_name(hass: HomeAssistant) -> None:
    """A counter of unknown unit is skipped, a nameless one gets its number."""
    loggers = payload_of(LOGGERS_PATH)
    loggers[11]["unit"] = 7
    loggers[12]["name"] = ""
    await setup(hass, routes={LOGGERS_PATH: loggers})
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{MAC}_logger_11_index") is None
    nameless = hass.states.get(entity_id(hass, "logger_12_index"))
    assert nameless is not None
    assert nameless.attributes["friendly_name"] == "ECODEVICES3 13 energy"


async def test_loggers_are_read_less_often(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Counters are only read again after their own interval."""
    await setup(hass)
    key = entity_id(hass, "logger_11_index")
    states = payload_of(LOGGER_STATES)
    states[11]["index"] = 4000000

    await refresh(hass, freezer, routes={LOGGER_STATES: states})
    state = hass.states.get(key)
    assert state is not None
    assert float(state.state) == pytest.approx(3745.569)

    await refresh(hass, freezer, routes={LOGGER_STATES: states}, delay=LOGGERS_INTERVAL)
    state = hass.states.get(key)
    assert state is not None
    assert float(state.state) == pytest.approx(4000)

    del states[11]
    await refresh(hass, freezer, routes={LOGGER_STATES: states}, delay=LOGGERS_INTERVAL)
    state = hass.states.get(key)
    assert state is not None
    assert state.state == STATE_UNKNOWN


async def test_device_without_counters(hass: HomeAssistant) -> None:
    """A device reporting no counter is never asked for their state."""
    entry = await setup(hass, routes={LOGGERS_PATH: [], LOGGER_STATES: AssertionError("not asked")})
    registry = er.async_get(hass)
    assert (
        len(er.async_entries_for_config_entry(registry, entry.entry_id))
        == 7 + 8 * 4 + 51 + 5 + 4 + 1 + 1 + SWITCHES
    )


async def test_diagnostic_sensors(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """The status of the device and of its meter input are diagnostic sensors."""
    await setup(hass)
    expected = {
        "error_status": "0x0000",
        "tic_mode": "standard",
        "tic_error_status": "0x0000",
        "tic_corrupted_frames": "919727",
    }
    registry = er.async_get(hass)
    for key, value in expected.items():
        state = hass.states.get(entity_id(hass, key))
        assert state is not None, key
        assert state.state == value, key
        entity = registry.async_get(entity_id(hass, key))
        assert entity is not None
        assert entity.entity_category is EntityCategory.DIAGNOSTIC

    config = payload_of(TIC_CONFIG_PATH)
    config[0]["nbFrameCorrupted"] = 919730
    config[0]["mode"] = "HISTORIQUE OK"
    await refresh(hass, freezer, routes={TIC_CONFIG_PATH: config}, delay=LOGGERS_INTERVAL)
    mode = hass.states.get(entity_id(hass, "tic_mode"))
    assert mode is not None
    assert mode.state == "historic"
    assert mode.attributes["options"] == ["standard", "historic"]

    config[0]["mode"] = "NO SIGNAL"
    await refresh(hass, freezer, routes={TIC_CONFIG_PATH: config}, delay=LOGGERS_INTERVAL)
    mode = hass.states.get(entity_id(hass, "tic_mode"))
    assert mode is not None
    assert mode.state == STATE_UNKNOWN
    state = hass.states.get(entity_id(hass, "tic_corrupted_frames"))
    assert state is not None
    assert state.state == "919730"

    # The meter input disappears: its sensors are unknown and it is no longer read.
    gone: dict[str | tuple[str, str], Any] = {
        TIC_CONFIG_PATH: [],
        TIC_PATH: AssertionError("not asked"),
    }
    await refresh(hass, freezer, routes=gone, delay=LOGGERS_INTERVAL)
    for key in ("tic_mode", "tic_east"):
        state = hass.states.get(entity_id(hass, key))
        assert state is not None
        assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_every_tic_label_is_reported(hass: HomeAssistant) -> None:
    """Every label of the frame has a sensor, known to the integration or not."""
    tic = payload_of(TIC_PATH)
    tic["XNEW"] = 42
    await setup(hass, routes={TIC_PATH: tic})

    expected = {
        "tic_smaxsn": ("11276", "VA"),
        "tic_ccasn": ("996", "W"),
        "tic_umoy1": ("227", "V"),
        "tic_pcoup": ("12", "kVA"),
        "tic_erq1": ("772.533", "kvarh"),
        "tic_ntarf": ("1", None),
        "tic_njourf1": ("0", None),
        "tic_stge": ("003A8100", None),
        "tic_vtic": ("02", None),
        "tic_xnew": ("42", None),
    }
    for key, (value, unit) in expected.items():
        state = hass.states.get(entity_id(hass, key))
        assert state is not None, key
        assert state.state == value, key
        assert state.attributes.get("unit_of_measurement") == unit, key

    reactive = hass.states.get(entity_id(hass, "tic_erq1"))
    assert reactive is not None
    assert reactive.attributes["friendly_name"] == "ECODEVICES3 TIC ERQ1 reactive energy Q1"
    unknown = hass.states.get(entity_id(hass, "tic_xnew"))
    assert unknown is not None
    assert unknown.attributes["friendly_name"] == "ECODEVICES3 TIC XNEW"


async def test_added_tic_labels_are_disabled(hass: HomeAssistant) -> None:
    """Labels beyond the usual ones exist but are disabled by default."""
    await setup(hass)
    for key in ("tic_smaxsn", "tic_ntarf", "tic_adsc", "tic_prm", "tic_stge", "tic_erq1"):
        assert disabled(hass, key), key


async def test_tic_entity_ids_are_the_labels(hass: HomeAssistant) -> None:
    """The entity ID of a meter sensor only holds its label, not its translated name."""
    await setup(hass)
    assert entity_id(hass, "tic_east") == "sensor.ecodevices3_tic_east"
    assert entity_id(hass, "tic_easf01") == "sensor.ecodevices3_tic_easf01"
    assert entity_id(hass, "tic_sinsts") == "sensor.ecodevices3_tic_sinsts"
    # Other sensors keep an entity ID made from their name.
    assert entity_id(hass, "tic_mode") == "sensor.ecodevices3_tic_mode"
    assert entity_id(hass, "voltage") == "sensor.ecodevices3_voltage"


def _tic_with_register(register: Any) -> dict[str | tuple[str, str], Any]:
    """Return the routes of a meter sending this status register."""
    tic = payload_of(TIC_PATH)
    tic["STGE"] = register
    return {TIC_PATH: tic}


async def test_tempo_colours(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """A Tempo meter announces the colour of today and tomorrow in its status register."""
    # Bits 24-25: today is blue; bits 26-27: tomorrow is red.
    await setup(hass, routes=_tic_with_register("0D3A8100"))
    today = hass.states.get(entity_id(hass, "tic_tempo_today"))
    tomorrow = hass.states.get(entity_id(hass, "tic_tempo_tomorrow"))
    assert today is not None
    assert tomorrow is not None
    assert today.state == "blue"
    assert tomorrow.state == "red"
    assert today.attributes["options"] == ["blue", "white", "red"]
    assert today.attributes["friendly_name"] == "ECODEVICES3 TIC Tempo colour today"

    # Tomorrow is not announced yet, today is white.
    await refresh(hass, freezer, routes=_tic_with_register("023A8100"))
    today = hass.states.get(entity_id(hass, "tic_tempo_today"))
    tomorrow = hass.states.get(entity_id(hass, "tic_tempo_tomorrow"))
    assert today is not None
    assert tomorrow is not None
    assert today.state == "white"
    assert tomorrow.state == STATE_UNKNOWN


async def test_tempo_tomorrow_exists_before_its_announcement(hass: HomeAssistant) -> None:
    """Both sensors exist as soon as today has a colour."""
    await setup(hass, routes=_tic_with_register("013A8100"))
    tomorrow = hass.states.get(entity_id(hass, "tic_tempo_tomorrow"))
    assert tomorrow is not None
    assert tomorrow.state == STATE_UNKNOWN


@pytest.mark.parametrize("register", ["003A8100", "unreadable", None])
async def test_no_tempo_sensor_without_tempo(hass: HomeAssistant, register: Any) -> None:
    """Any other contract announces no colour: the sensors are not created."""
    await setup(hass, routes=_tic_with_register(register))
    registry = er.async_get(hass)
    for key in ("tic_tempo_today", "tic_tempo_tomorrow"):
        assert registry.async_get_entity_id("sensor", DOMAIN, f"{MAC}_{key}") is None


async def test_water_flow(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """A pulse input that counts water reports its instantaneous flow."""
    await setup(hass)
    flow = hass.states.get(entity_id(hass, "pulse_1_flow"))
    assert flow is not None
    assert flow.state == "0.0"
    assert flow.attributes["unit_of_measurement"] == "L/min"
    assert flow.attributes["device_class"] == "volume_flow_rate"
    assert flow.attributes["friendly_name"] == "ECODEVICES3 Eau flow"
    # The other pulse inputs count nothing: no sensor.
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{MAC}_pulse_2_flow") is None

    payload = payload_of(ED3_PATH)
    payload["Pulse_inst"] = [12500, 0, 0, 0]
    await refresh(hass, freezer, payload)
    flow = hass.states.get(entity_id(hass, "pulse_1_flow"))
    assert flow is not None
    assert flow.state == "12.5"

    payload["Pulse_inst"] = []
    await refresh(hass, freezer, payload)
    flow = hass.states.get(entity_id(hass, "pulse_1_flow"))
    assert flow is not None
    assert flow.state == STATE_UNKNOWN


async def test_weather_is_disabled_by_default(hass: HomeAssistant) -> None:
    """The weather of the dashboard is there for who wants it."""
    await setup(hass)
    for key in ("temperature", "humidity", "pressure", "wind_speed", "clouds"):
        assert disabled(hass, f"weather_{key}")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_weather(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """The weather of the dashboard is reported with its units and follows the device."""
    await setup(hass)
    expected = {
        "temperature": (4.0, "°C"),
        "humidity": (95, "%"),
        "pressure": (1004, "hPa"),
        "wind_speed": (3.1, "km/h"),
        "clouds": (100, "%"),
    }
    for key, (value, unit) in expected.items():
        state = hass.states.get(entity_id(hass, f"weather_{key}"))
        assert state is not None, key
        assert float(state.state) == pytest.approx(value)
        assert state.attributes["unit_of_measurement"] == unit
    warmer = payload_of(WEATHER_PATH)
    warmer["temperature"] = 6.5
    with patch_system_info(routes={WEATHER_PATH: warmer}):
        freezer.tick(LOGGERS_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    state = hass.states.get(entity_id(hass, "weather_temperature"))
    assert state is not None
    assert float(state.state) == pytest.approx(6.5)


@pytest.mark.parametrize(
    "answer", [EcoDevices3ResponseError("Unexpected HTTP status 404"), {"bEnable": False}]
)
async def test_device_without_weather(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, answer: Any
) -> None:
    """A device without weather, or with it turned off, works and is not asked again."""
    await setup(hass, routes={WEATHER_PATH: answer})
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{MAC}_weather_temperature") is None
    with patch_system_info(routes={WEATHER_PATH: AssertionError("not asked")}):
        freezer.tick(LOGGERS_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    state = hass.states.get(entity_id(hass, "error_status"))
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

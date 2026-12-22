"""Tests of the relay switches."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.gce_ecodevices3.api import EcoDevices3ConnectionError
from custom_components.gce_ecodevices3.const import DOMAIN
from custom_components.gce_ecodevices3.coordinator import (
    LOGGERS_INTERVAL,
    UPDATE_INTERVAL,
    X8R_GONE_AFTER,
)
from custom_components.gce_ecodevices3.switch import COMMAND_HOLD

from .ha_common import MAC, X8R_PATH, ed3_payload, mock_entry, patch_system_info, payload_of

type Routes = dict[str | tuple[str, str], Any]


async def setup(
    hass: HomeAssistant, ed3: dict[str, Any] | None = None, routes: Routes | None = None
) -> MockConfigEntry:
    """Load the integration against the fake device."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info(ed3=ed3, routes=routes):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def entity_id(hass: HomeAssistant, key: str) -> str:
    """Return the switch created for a key of the device."""
    found = er.async_get(hass).async_get_entity_id("switch", DOMAIN, f"{MAC}_{key}")
    assert found is not None, key
    return found


async def call(hass: HomeAssistant, action: str, key: str) -> None:
    """Call a switch action on the entity of a key."""
    await hass.services.async_call(
        "switch", action, {"entity_id": entity_id(hass, key)}, blocking=True
    )


async def test_switches_are_created(hass: HomeAssistant) -> None:
    """Every relay of the device and of its extension is a switch."""
    entry = await setup(hass)
    registry = er.async_get(hass)
    switches = [entity for entity in registry.entities.values() if entity.domain == "switch"]
    assert len(switches) == 2 + 8

    relay = hass.states.get(entity_id(hass, "relay_1"))
    assert relay is not None
    assert relay.state == STATE_OFF
    assert relay.attributes["friendly_name"] == "ECODEVICES3 Relay 1"

    extension = hass.states.get(entity_id(hass, "x8r_0_relay_8"))
    assert extension is not None
    assert extension.state == STATE_OFF
    assert extension.attributes["friendly_name"] == "X8R N°0 Relay 8"

    # The extension is a device of its own, connected through the EcoDevices 3.
    devices = dr.async_get(hass)
    main = devices.async_get_device_by_identifier((DOMAIN, MAC), entry.entry_id)
    x8r = devices.async_get_device_by_identifier((DOMAIN, f"{MAC}_x8r_0"), entry.entry_id)
    assert main is not None
    assert x8r is not None
    assert x8r.via_device_id == main.id
    assert (x8r.model, x8r.manufacturer) == ("X-8R", "GCE Electronics")
    assert main.configuration_url == "http://192.0.2.10"
    assert x8r.configuration_url == "http://192.0.2.10/object/x8r"
    entity = registry.async_get(entity_id(hass, "x8r_0_relay_8"))
    assert entity is not None
    assert entity.device_id == x8r.id


async def test_nameless_extension(hass: HomeAssistant) -> None:
    """An extension without name is named after its model and position."""
    x8r = payload_of(X8R_PATH)
    x8r[0]["name"] = ""
    await setup(hass, routes={X8R_PATH: x8r})
    state = hass.states.get(entity_id(hass, "x8r_0_relay_1"))
    assert state is not None
    assert state.attributes["friendly_name"] == "X-8R 1 Relay 1"


async def test_relay_command(hass: HomeAssistant) -> None:
    """A command is sent to the device and the state shown is the one read back."""
    await setup(hass)
    switched = ed3_payload()
    switched["Relay_state"] = [False, True]
    with patch_system_info(ed3=switched) as device:
        await call(hass, "turn_on", "relay_2")
    assert device.commands == ["/api/object/ed3/0/SetOnR/2"]
    state = hass.states.get(entity_id(hass, "relay_2"))
    assert state is not None
    assert state.state == STATE_ON

    with patch_system_info() as device:
        await call(hass, "turn_off", "relay_2")
    assert device.commands == ["/api/object/ed3/0/SetOffR/2"]
    state = hass.states.get(entity_id(hass, "relay_2"))
    assert state is not None
    assert state.state == STATE_OFF


async def test_extension_relay_command(hass: HomeAssistant) -> None:
    """A relay of an extension is commanded through the extension."""
    await setup(hass)
    switched = payload_of(X8R_PATH)
    switched[0]["state"][2] = True
    with patch_system_info(routes={X8R_PATH: switched}) as device:
        await call(hass, "turn_on", "x8r_0_relay_3")
    assert device.commands == ["/api/ebx/x8r/0/SetOnR/3"]
    state = hass.states.get(entity_id(hass, "x8r_0_relay_3"))
    assert state is not None
    assert state.state == STATE_ON

    with patch_system_info() as device:
        await call(hass, "turn_off", "x8r_0_relay_3")
    assert device.commands == ["/api/ebx/x8r/0/SetOffR/3"]


async def test_failed_command(hass: HomeAssistant) -> None:
    """A command the device does not take is reported to the user."""
    await setup(hass)
    failure: Routes = {"/api/object/ed3/0/SetOnR/1": EcoDevices3ConnectionError("down")}
    with patch_system_info(routes=failure), pytest.raises(HomeAssistantError) as error:
        await call(hass, "turn_on", "relay_1")
    assert error.value.translation_key == "command_failed"
    state = hass.states.get(entity_id(hass, "relay_1"))
    assert state is not None
    assert state.state == STATE_OFF


async def test_device_without_extension(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Without extension only the relays of the device exist, and it is not asked again."""
    await setup(hass, routes={X8R_PATH: []})
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("switch", DOMAIN, f"{MAC}_x8r_0_relay_1") is None
    with patch_system_info(routes={X8R_PATH: AssertionError("not asked")}) as device:
        await call(hass, "turn_on", "relay_1")
        assert device.commands == ["/api/object/ed3/0/SetOnR/1"]
        # The device still says off: the state asked for is shown for a while...
        state = hass.states.get(entity_id(hass, "relay_1"))
        assert state is not None
        assert state.state == STATE_ON
        # ... then what the device says, when it never confirms.
        freezer.tick(timedelta(seconds=COMMAND_HOLD + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    state = hass.states.get(entity_id(hass, "relay_1"))
    assert state is not None
    assert state.state == STATE_OFF


async def test_unnamed_and_unknown_relays(hass: HomeAssistant) -> None:
    """A nameless relay gets its number; a state not sent is unknown."""
    ed3 = ed3_payload()
    ed3["RelayName"] = ["", "Pompe"]
    ed3["Relay_state"] = [None, True]
    await setup(hass, ed3=ed3)
    first = hass.states.get(entity_id(hass, "relay_1"))
    assert first is not None
    assert first.state == STATE_UNKNOWN
    assert first.attributes["friendly_name"] == "ECODEVICES3 Relay 1"
    second = hass.states.get(entity_id(hass, "relay_2"))
    assert second is not None
    assert second.state == STATE_ON
    assert second.attributes["friendly_name"] == "ECODEVICES3 Pompe"


async def test_relay_no_longer_reported(hass: HomeAssistant) -> None:
    """Relays the device stops reporting become unavailable."""
    await setup(hass)
    ed3 = ed3_payload()
    ed3["RelayName"] = ["Relay 1"]
    ed3["Relay_state"] = [False]
    with patch_system_info(ed3=ed3, routes={X8R_PATH: []}):
        await call(hass, "turn_off", "relay_1")
    for key in ("relay_2", "x8r_0_relay_1"):
        state = hass.states.get(entity_id(hass, key))
        assert state is not None
        assert state.state == STATE_UNAVAILABLE


async def test_entry_unloaded_while_waiting(hass: HomeAssistant) -> None:
    """Unloading right after a command leaves nothing pending."""
    entry = await setup(hass)
    with patch_system_info():
        await call(hass, "turn_on", "relay_1")
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    state = hass.states.get(entity_id(hass, "relay_1"))
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    routes: Routes | None = None,
    times: int = 1,
    delay: timedelta = UPDATE_INTERVAL + timedelta(seconds=1),
) -> None:
    """Let polling intervals pass against the fake device."""
    with patch_system_info(routes=routes):
        for _ in range(times):
            freezer.tick(delay)
            async_fire_time_changed(hass)
            await hass.async_block_till_done()


def x8r_device(
    hass: HomeAssistant, entry: MockConfigEntry, index: int = 0
) -> dr.DeviceEntry | None:
    """Return the device of an extension."""
    return dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"{MAC}_x8r_{index}"), entry.entry_id
    )


async def test_extension_added_while_running(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """An X-8R added to the device appears without reloading."""
    entry = await setup(hass, routes={X8R_PATH: []})
    assert x8r_device(hass, entry) is None

    # Without extension the device is only asked now and then.
    await poll(hass, freezer, routes={X8R_PATH: AssertionError("not asked")})
    await poll(hass, freezer, delay=LOGGERS_INTERVAL + timedelta(seconds=1))

    assert x8r_device(hass, entry) is not None
    state = hass.states.get(entity_id(hass, "x8r_0_relay_8"))
    assert state is not None
    assert state.state == STATE_OFF
    # It is then followed like one known from the start, and created only once.
    await poll(hass, freezer, times=2)
    registry = er.async_get(hass)
    switches = [entity for entity in registry.entities.values() if entity.domain == "switch"]
    assert len(switches) == 2 + 8


async def test_extension_removed_while_running(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """An X-8R the device no longer lists is removed, but not on the first odd answer."""
    entry = await setup(hass)
    registry = er.async_get(hass)

    await poll(hass, freezer, routes={X8R_PATH: []}, times=X8R_GONE_AFTER - 1)
    assert x8r_device(hass, entry) is not None
    state = hass.states.get(entity_id(hass, "x8r_0_relay_1"))
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # Listed again: the count starts over.
    await poll(hass, freezer)
    await poll(hass, freezer, routes={X8R_PATH: []}, times=X8R_GONE_AFTER - 1)
    assert x8r_device(hass, entry) is not None

    await poll(hass, freezer, routes={X8R_PATH: []})
    assert x8r_device(hass, entry) is None
    assert registry.async_get_entity_id("switch", DOMAIN, f"{MAC}_x8r_0_relay_1") is None
    assert registry.async_get_entity_id("switch", DOMAIN, f"{MAC}_relay_1") is not None

    # Put back on the device later, it is created again.
    await poll(hass, freezer, delay=LOGGERS_INTERVAL + timedelta(seconds=1))
    assert x8r_device(hass, entry) is not None
    state = hass.states.get(entity_id(hass, "x8r_0_relay_1"))
    assert state is not None
    assert state.state == STATE_OFF


async def test_extension_removed_while_stopped(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """An X-8R registered earlier and gone at startup is removed as well."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, f"{MAC}_x8r_1")}, name="Old X-8R"
    )
    with patch_system_info():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert x8r_device(hass, entry, 1) is not None

    await poll(hass, freezer, times=X8R_GONE_AFTER)

    assert x8r_device(hass, entry, 1) is None
    assert x8r_device(hass, entry, 0) is not None


async def test_extension_already_deleted_by_hand(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """An X-8R whose device was deleted in Home Assistant is simply forgotten."""
    entry = await setup(hass)
    device = x8r_device(hass, entry)
    assert device is not None
    dr.async_get(hass).async_remove_device(device.id)

    await poll(hass, freezer, routes={X8R_PATH: []}, times=X8R_GONE_AFTER)

    assert x8r_device(hass, entry) is None
    relay = hass.states.get(entity_id(hass, "relay_1"))
    assert relay is not None
    assert relay.state != STATE_UNAVAILABLE

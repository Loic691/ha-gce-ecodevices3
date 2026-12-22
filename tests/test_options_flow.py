"""Tests of the options flow, which chooses what the device tells at once."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.network import NoURLAvailableError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.gce_ecodevices3.api import (
    EcoDevices3AuthError,
    EcoDevices3ConnectionError,
    EcoDevices3Error,
    EcoDevices3ResponseError,
)

from .conftest import load_fixture
from .ha_common import X8R_PATH, ed3_payload, mock_entry, patch_system_info, payload_of

PUSH_PATH = "/api/object/push"
HOME_ASSISTANT = "http://192.0.2.20:8123"
USED_PUSH = "1179648"
EMPTY_PUSH = "1179649"


def pushes(address: str = "192.0.2.10") -> list[dict[str, Any]]:
    """Return two pushes: one that calls an address, one that is empty."""
    payload: list[dict[str, Any]] = json.loads(load_fixture("pushes.json"))
    payload[0]["addressIP"] = address
    return payload


async def start(
    hass: HomeAssistant,
    routes: dict[Any, Any] | None = None,
    *,
    options: dict[str, Any] | None = None,
    ed3: dict[str, Any] | None = None,
) -> tuple[MockConfigEntry, dict[str, Any]]:
    """Load an entry and open its options flow."""
    await hass.config.async_update(internal_url=HOME_ASSISTANT)
    base = mock_entry()
    entry = MockConfigEntry(
        domain=base.domain,
        title=base.title,
        unique_id=base.unique_id,
        data=dict(base.data),
        options=options or {},
    )
    entry.add_to_hass(hass)
    with patch_system_info(ed3=ed3, routes={PUSH_PATH: pushes(), **(routes or {})}):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        result = await hass.config_entries.options.async_init(entry.entry_id)
    return entry, dict(result)


async def submit(
    hass: HomeAssistant, result: dict[str, Any], data: dict[str, Any]
) -> dict[str, Any]:
    """Answer the current step."""
    return dict(await hass.config_entries.options.async_configure(result["flow_id"], data))


def offered(result: dict[str, Any], field: str) -> list[str]:
    """Return the values a field of the current form offers."""
    for key, selector in result["data_schema"].schema.items():
        if key == field:
            return [option["value"] for option in selector.config["options"]]
    return []


async def test_empty_push_and_elements(hass: HomeAssistant) -> None:
    """An empty push is taken without warning; the choice is kept."""
    entry, result = await start(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert offered(result, "push_id") == [USED_PUSH, EMPTY_PUSH]

    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    assert result["step_id"] == "elements"
    assert offered(result, "relays") == ["1", "2"]
    assert offered(result, "x8r_relays") == [f"4259840:{number}" for number in range(1, 9)]
    wired = offered(result, "meter_pulses")
    free = offered(result, "pulses")
    assert sorted(wired + free) == ["1", "2", "3", "4"]
    assert wired

    result = await submit(hass, result, {"relays": ["1", "2"], "x8r_relays": ["4259840:3"]})
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {
        "push": "Push N°1",
        "address": "192.0.2.20:8123",
        "elements": "3",
        "rules": "6",
        "scenes": "1",
    }

    result = await submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        "push_id": 1179649,
        "relays": ["1", "2"],
        "x8r_relays": ["4259840:3"],
        "pulses": [],
        "meter_pulses": [],
    }


async def test_push_in_use_asks_first(hass: HomeAssistant) -> None:
    """A push that calls another address is only taken after a warning."""
    _, result = await start(hass)

    result = await submit(hass, result, {"push_id": USED_PUSH})
    assert result["step_id"] == "push_in_use"
    assert result["description_placeholders"] == {
        "push": "Home Assistant",
        "address": "192.0.2.10:8123",
    }

    result = await submit(hass, result, {})
    assert result["step_id"] == "elements"


async def test_push_already_calling_home_assistant(hass: HomeAssistant) -> None:
    """A push that already calls Home Assistant needs no warning."""
    _, result = await start(hass, {PUSH_PATH: pushes("192.0.2.20")})

    result = await submit(hass, result, {"push_id": USED_PUSH})
    assert result["step_id"] == "elements"


async def test_nothing_ticked(hass: HomeAssistant) -> None:
    """At least one relay or input is needed."""
    _, result = await start(hass)
    result = await submit(hass, result, {"push_id": EMPTY_PUSH})

    result = await submit(hass, result, {})
    assert result["step_id"] == "elements"
    assert result["errors"] == {"base": "nothing_selected"}

    result = await submit(hass, result, {"pulses": offered(result, "pulses")[:1]})
    assert result["step_id"] == "confirm"


async def test_many_elements_need_several_scenes(hass: HomeAssistant) -> None:
    """Twelve rules fit in a scene: more elements need more scenes."""
    _, result = await start(hass)
    result = await submit(hass, result, {"push_id": EMPTY_PUSH})

    result = await submit(
        hass, result, {"relays": ["1"], "x8r_relays": offered(result, "x8r_relays")}
    )
    placeholders = result["description_placeholders"]
    assert (placeholders["elements"], placeholders["rules"], placeholders["scenes"]) == (
        "9",
        "18",
        "2",
    )


async def test_previous_choice_is_shown_again(hass: HomeAssistant) -> None:
    """The push and the lines chosen before are ticked again, if they still exist."""
    _, result = await start(
        hass,
        options={
            "push_id": 1179649,
            "relays": ["2", "9"],
            "x8r_relays": ["4259840:3"],
            "pulses": [],
            "meter_pulses": [],
        },
    )
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }
    assert suggested == {"push_id": EMPTY_PUSH}

    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }
    assert suggested["relays"] == ["2"]
    assert suggested["x8r_relays"] == ["4259840:3"]


async def test_vanished_push_is_not_suggested(hass: HomeAssistant) -> None:
    """A push that no longer exists is not offered again."""
    _, result = await start(hass, options={"push_id": 42})
    assert all(not key.description for key in result["data_schema"].schema)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (EcoDevices3AuthError("x"), "invalid_auth"),
        (EcoDevices3ConnectionError("x"), "cannot_connect"),
        (EcoDevices3ResponseError("x"), "invalid_response"),
    ],
)
async def test_device_does_not_give_its_pushes(
    hass: HomeAssistant, error: EcoDevices3Error, reason: str
) -> None:
    """The flow stops when the pushes cannot be read."""
    _, result = await start(hass, {PUSH_PATH: error})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


async def test_no_push(hass: HomeAssistant) -> None:
    """A device without push cannot be set from here."""
    _, result = await start(hass, {PUSH_PATH: []})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_push"


async def test_unknown_local_address(hass: HomeAssistant) -> None:
    """Without its own local address, Home Assistant cannot be called."""
    with patch(
        "custom_components.gce_ecodevices3.config_flow.get_url", side_effect=NoURLAvailableError
    ):
        _, result = await start(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_local_address"


async def test_nothing_to_follow(hass: HomeAssistant) -> None:
    """A device that names no object and has no extension has nothing to follow."""
    ed3 = ed3_payload()
    del ed3["_id"]
    _, result = await start(hass, {X8R_PATH: []}, ed3=ed3)

    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "nothing_to_follow"


async def test_extension_without_identifier_is_left_out(hass: HomeAssistant) -> None:
    """Relays of an extension the device does not identify are not offered."""
    x8r = payload_of(X8R_PATH)
    del x8r[0]["_id"]
    _, result = await start(hass, {X8R_PATH: x8r})

    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    assert offered(result, "x8r_relays") == []
    assert offered(result, "relays") == ["1", "2"]

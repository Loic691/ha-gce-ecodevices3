"""Tests of the options flow, which chooses what the device tells at once."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.network import NoURLAvailableError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.gce_ecodevices3 import push_setup, scenario
from custom_components.gce_ecodevices3.api import (
    EcoDevices3AuthError,
    EcoDevices3ConnectionError,
    EcoDevices3Error,
    EcoDevices3ResponseError,
)
from custom_components.gce_ecodevices3.push_setup import Created, PushSetupError

from .conftest import load_fixture
from .ha_common import X8R_PATH, ed3_payload, mock_entry, patch_system_info, payload_of

APPLY = "custom_components.gce_ecodevices3.config_flow.async_apply"
REMOVE = "custom_components.gce_ecodevices3.config_flow.async_remove"
SNAPSHOT = "custom_components.gce_ecodevices3.config_flow.async_snapshot"
NOTED = {"scenes": [[1, "Watering", [2], True]], "rules": [[2, "Rule", [3], [1, 4], True]]}
CHOICE = {
    "relays": ["1", "2"],
    "x8r_relays": ["4259840:3"],
    "pulses": [],
    "meter_pulses": [],
}
PUSH_PATH = "/api/object/push"
SCENE_PATH = "/api/rule-engine/scene"
RULE_PATH = "/api/rule-engine/rule"
HOME_ASSISTANT = "http://192.0.2.20:8123"
USED_PUSH = "1179648"
EMPTY_PUSH = "1179649"
ED3 = 1245184
SCENE = 10551300
FIRST_RULE = 10616900


def pushes(address: str = "192.0.2.10") -> list[dict[str, Any]]:
    """Return two pushes: one that calls an address, one that is empty."""
    payload: list[dict[str, Any]] = json.loads(load_fixture("pushes.json"))
    payload[0]["addressIP"] = address
    return payload


def on_device(
    choice: dict[str, list[str]], push: str = EMPTY_PUSH, *, scene: int = SCENE
) -> dict[str, list[dict[str, Any]]]:
    """Return the scene and the rules a push has on the device when it follows a choice."""
    first = FIRST_RULE + (scene - SCENE) * 100
    rules = [
        {
            "_id": first + position * 2 + number,
            "name": f"HA {element.key} {state}",
            "inputList": [*operators, element.source],
            "outputList": [scenario.ACTION_SET_ON, scenario.push_send(int(push))],
            "ioEnable": True,
        }
        for position, element in enumerate(push_setup.elements_of(choice, ED3))
        for number, (state, operators) in enumerate((("on", ()), ("off", (1,))))
    ]
    scenes = [
        {
            "_id": scene,
            "name": "HA Push",
            "ruleList": [rule["_id"] for rule in rules],
            "ioEnable": True,
        }
    ]
    return {SCENE_PATH: scenes, RULE_PATH: rules}


def created_of(device: dict[str, list[dict[str, Any]]]) -> Created:
    """Return what the flow must find for a push in what the device holds."""
    return Created(
        tuple(scene["_id"] for scene in device[SCENE_PATH]),
        tuple(rule["_id"] for rule in device[RULE_PATH]),
    )


async def start(
    hass: HomeAssistant,
    routes: dict[Any, Any] | None = None,
    *,
    ed3: dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
    menu: str | None = "add",
) -> tuple[MockConfigEntry, dict[str, Any]]:
    """Load an entry and open its options flow: the device is read, then the menu shown.

    ``menu`` is the entry of the menu to take; ``None`` stays on the menu.
    """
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
    known: dict[Any, Any] = {PUSH_PATH: pushes(), SCENE_PATH: [], RULE_PATH: []}
    with patch_system_info(ed3=ed3, routes={**known, **(routes or {})}):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        result = await hass.config_entries.options.async_init(entry.entry_id)
    if menu is not None and result["type"] is FlowResultType.MENU:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": menu}
        )
    return entry, dict(result)


async def submit(
    hass: HomeAssistant, result: dict[str, Any], data: dict[str, Any]
) -> dict[str, Any]:
    """Answer the current step."""
    return dict(await hass.config_entries.options.async_configure(result["flow_id"], data))


def options_of(result: dict[str, Any], field: str) -> list[dict[str, str]]:
    """Return the lines a field of the current form offers."""
    for key, selector in result["data_schema"].schema.items():
        if key == field:
            return list(selector.config["options"])
    return []


def offered(result: dict[str, Any], field: str) -> list[str]:
    """Return the values a field of the current form offers."""
    return [option["value"] for option in options_of(result, field)]


def suggested(result: dict[str, Any]) -> dict[str, Any]:
    """Return the lines already ticked on the current form."""
    return {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }


@pytest.fixture
def noted() -> Any:
    """Note fixed scenes and rules instead of reading the device."""
    with patch(SNAPSHOT, AsyncMock(return_value=NOTED)) as snapshot:
        yield snapshot


@pytest.mark.usefixtures("noted")
async def test_empty_push_and_elements(hass: HomeAssistant) -> None:
    """With nothing set, the menu only offers to add; a free push is chosen and lines ticked."""
    entry, result = await start(hass, options={"pushes": {"old": {}}, "snapshot": NOTED}, menu=None)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["add"]
    assert result["description_placeholders"] == {
        "max": "6",
        "status": "- Home Assistant : 0/6\n- Push N°1 : 0/6",
    }

    result = await submit(hass, result, {"next_step_id": "add"})
    assert result["step_id"] == "add"
    assert result["description_placeholders"] == {"max": "6"}
    assert [option["label"] for option in options_of(result, "push_id")] == [
        "Home Assistant - 192.0.2.10:8123 - 0/6",
        "Push N°1 - 0/6",
    ]

    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    assert result["step_id"] == "elements"
    assert result["description_placeholders"]["push"] == "Push N°1"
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
        "scene": "HA Push N°1",
    }

    with patch(APPLY, AsyncMock(return_value=Created((7,), (8, 9)))) as applied:
        result = await submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # Nothing is remembered, and what an earlier version kept is dropped.
    assert entry.options == {}
    sent = applied.call_args.kwargs
    assert (sent["push_id"], sent["address"], sent["port"]) == (1179649, "192.0.2.20", 8123)
    assert sent["webhook_path"] == f"/api/webhook/{entry.data[CONF_WEBHOOK_ID]}"
    assert [element.key for element in sent["elements"]] == ["r1", "r2", "x0r3"]
    assert (sent["previous"], sent["snapshot"], sent["scene"]) == (Created(), NOTED, "HA Push N°1")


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
    """A free push needs at least one relay or input."""
    _, result = await start(hass)
    result = await submit(hass, result, {"push_id": EMPTY_PUSH})

    result = await submit(hass, result, {})
    assert result["step_id"] == "elements"
    assert result["errors"] == {"base": "nothing_selected"}

    result = await submit(hass, result, {"pulses": offered(result, "pulses")[:1]})
    assert result["step_id"] == "confirm"


async def test_a_push_follows_six_lines_at_most(hass: HomeAssistant) -> None:
    """A push has one scene of twelve rules: a seventh line is refused on the form."""
    _, result = await start(hass)
    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    relays = offered(result, "x8r_relays")

    result = await submit(hass, result, {"relays": ["1"], "x8r_relays": relays})
    assert result["step_id"] == "elements"
    assert result["errors"] == {"base": "too_many"}
    assert result["description_placeholders"] == {
        "push": "Push N°1",
        "ticked": "9",
        "fits": "6",
        "max": "6",
    }

    result = await submit(hass, result, {"relays": ["1"], "x8r_relays": relays[:5]})
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"]["rules"] == "12"


async def test_request_too_long_is_refused_before_writing(hass: HomeAssistant) -> None:
    """Lines that would not fit in the request of the push are counted on the form."""
    _, result = await start(hass)
    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    with patch("custom_components.gce_ecodevices3.config_flow.max_elements", return_value=1):
        result = await submit(hass, result, {"relays": ["1", "2"]})
        assert result["errors"] == {"base": "too_many"}
        assert result["description_placeholders"]["fits"] == "1"

        result = await submit(hass, result, {"relays": ["1"]})
    assert result["step_id"] == "confirm"


@pytest.mark.usefixtures("noted")
async def test_what_is_set_is_read_on_the_device(hass: HomeAssistant) -> None:
    """A push that is set is shown with its lines, read on the device, and can be modified."""
    device = on_device(CHOICE)
    _, result = await start(hass, device, menu=None)
    assert result["menu_options"] == ["add", "change", "remove"]
    assert (
        result["description_placeholders"]["status"] == "- Home Assistant : 0/6\n- Push N°1 : 3/6"
    )

    result = await submit(hass, result, {"next_step_id": "change"})
    assert result["step_id"] == "change"
    # Only the push that is set can be modified.
    assert [option["label"] for option in options_of(result, "push_id")] == ["Push N°1 - 3/6"]

    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    assert result["step_id"] == "elements"
    ticked = suggested(result)
    assert (ticked["relays"], ticked["x8r_relays"]) == (["1", "2"], ["4259840:3"])

    result = await submit(hass, result, {"relays": ["1"]})
    with patch(APPLY, AsyncMock(return_value=Created())) as applied:
        result = await submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # What the device holds for this push is what the change starts from.
    assert applied.call_args.kwargs["previous"] == created_of(device)


async def test_line_followed_by_another_push_is_not_offered(hass: HomeAssistant) -> None:
    """A second push is not offered what the first follows; a set push needs no warning."""
    choice = {"relays": ["1", "2"], "pulses": ["2"], "meter_pulses": ["1"]}
    _, result = await start(hass, on_device(choice))

    result = await submit(hass, result, {"push_id": USED_PUSH})
    result = await submit(hass, result, {})
    assert offered(result, "relays") == []
    assert sorted(offered(result, "pulses") + offered(result, "meter_pulses")) == ["3", "4"]
    assert len(offered(result, "x8r_relays")) == 8


@pytest.mark.usefixtures("noted")
async def test_unticking_everything_removes_the_push(hass: HomeAssistant) -> None:
    """With no line left, the scene and the rules found for the push are removed."""
    device = on_device(CHOICE)
    entry, result = await start(hass, device, menu="change")
    result = await submit(hass, result, {"push_id": EMPTY_PUSH})

    result = await submit(hass, result, {})
    assert result["step_id"] == "remove_confirm"
    assert result["description_placeholders"] == {"push": "Push N°1"}

    with patch(REMOVE, AsyncMock()) as removed:
        result = await submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert removed.call_args.args[1:] == (created_of(device), NOTED)
    assert entry.options == {}


@pytest.mark.usefixtures("noted")
async def test_unsound_push_is_removed_not_repaired(hass: HomeAssistant) -> None:
    """A push whose rules are not all in its scene is only offered to be removed."""
    device = on_device(CHOICE)
    device[SCENE_PATH][0]["ruleList"] = device[SCENE_PATH][0]["ruleList"][:3]
    _, result = await start(hass, device, menu=None)
    # It cannot be modified: only removed, then added again.
    assert result["menu_options"] == ["add", "remove"]
    assert result["description_placeholders"]["status"].endswith("- Push N°1 : ?")

    result = await submit(hass, result, {"next_step_id": "remove"})
    assert [option["label"] for option in options_of(result, "push_id")] == ["Push N°1 - ?"]

    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    assert result["step_id"] == "repair"
    assert result["description_placeholders"] == {"push": "Push N°1"}

    with patch(REMOVE, AsyncMock()) as removed:
        result = await submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert removed.call_args.args[1] == created_of(device)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (EcoDevices3AuthError("x"), "invalid_auth"),
        (EcoDevices3ConnectionError("x"), "cannot_connect"),
        (EcoDevices3ResponseError("x"), "invalid_response"),
    ],
)
async def test_device_cannot_be_read(
    hass: HomeAssistant, error: EcoDevices3Error, reason: str
) -> None:
    """The flow stops when the device cannot be read."""
    _, result = await start(hass, {RULE_PATH: error})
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


async def confirm(hass: HomeAssistant) -> tuple[Any, Any]:
    """Go to the last screen with one relay ticked."""
    entry, result = await start(hass)
    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    return entry, await submit(hass, result, {"relays": ["1"]})


@pytest.mark.usefixtures("noted")
async def test_device_refuses(hass: HomeAssistant, caplog: pytest.LogCaptureFixture) -> None:
    """A refusal ends the flow and is logged with its cause; nothing is kept."""
    entry, result = await confirm(hass)
    error = PushSetupError("refused")
    error.__cause__ = EcoDevices3ResponseError("Unexpected HTTP status 400")
    with patch(APPLY, AsyncMock(side_effect=error)):
        result = await submit(hass, result, {})

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "refused")
    assert "refused (Unexpected HTTP status 400)" in caplog.text
    assert entry.options == {}


async def test_device_cannot_be_noted(hass: HomeAssistant) -> None:
    """Nothing is sent when the scenes of the user cannot be read first."""
    _, result = await confirm(hass)
    error = PushSetupError("cannot_connect")
    with patch(SNAPSHOT, AsyncMock(side_effect=error)), patch(APPLY, AsyncMock()) as applied:
        result = await submit(hass, result, {})

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "cannot_connect")
    applied.assert_not_called()


async def test_one_setup_at_a_time(hass: HomeAssistant) -> None:
    """While a setup writes to the device, a second one is refused."""
    entry, result = await confirm(hass)
    async with entry.runtime_data.setup_lock:
        with patch(SNAPSHOT, AsyncMock()) as snapshot:
            result = await submit(hass, result, {})

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "busy")
    snapshot.assert_not_called()


@pytest.mark.usefixtures("noted")
async def test_remove_from_the_menu(hass: HomeAssistant) -> None:
    """The menu removes a push that is set, after a confirmation."""
    device = on_device(CHOICE)
    entry, result = await start(hass, device, menu="remove")
    assert result["step_id"] == "remove"
    assert [option["label"] for option in options_of(result, "push_id")] == ["Push N°1 - 3/6"]

    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    assert result["step_id"] == "remove_confirm"
    assert result["description_placeholders"] == {"push": "Push N°1"}

    with patch(REMOVE, AsyncMock()) as removed:
        result = await submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert removed.call_args.args[1:] == (created_of(device), NOTED)
    assert entry.options == {}


async def test_every_push_set_leaves_nothing_to_add(hass: HomeAssistant) -> None:
    """When each push is set, the menu no longer offers to add one."""
    first = on_device({"relays": ["1"]}, USED_PUSH)
    second = on_device({"relays": ["2"]}, EMPTY_PUSH, scene=SCENE + 1)
    device = {path: first[path] + second[path] for path in (SCENE_PATH, RULE_PATH)}
    _, result = await start(hass, device, menu=None)
    assert result["menu_options"] == ["change", "remove"]

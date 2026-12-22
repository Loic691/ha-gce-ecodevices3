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
MISSING = "custom_components.gce_ecodevices3.config_flow.async_missing"
RESTORE = "custom_components.gce_ecodevices3.config_flow.async_restore"
NOTED = {"scenes": [[1, "Watering", [2], True]], "rules": [[2, "Rule", [3], [1, 4], True]]}
CHOICE = {
    "relays": ["1", "2"],
    "x8r_relays": ["4259840:3"],
    "pulses": [],
    "meter_pulses": [],
}
GROUP = {**CHOICE, "created_scenes": [7], "created_rules": [8, 9]}
PUSH_PATH = "/api/object/push"
HOME_ASSISTANT = "http://192.0.2.20:8123"
USED_PUSH = "1179648"
EMPTY_PUSH = "1179649"
SET = {"pushes": {EMPTY_PUSH: GROUP}}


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
    menu: str | None = None,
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
        if menu:
            # The pushes are read as soon as this choice is made.
            assert menu in result["menu_options"]
            result = await hass.config_entries.options.async_configure(
                result["flow_id"], {"next_step_id": menu}
            )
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
    assert result["step_id"] == "push"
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
        "scene": "Home Assistant - Push N°1",
    }

    with (
        patch(SNAPSHOT, AsyncMock(return_value=NOTED)),
        patch(APPLY, AsyncMock(return_value=Created((7,), (8, 9)))) as applied,
    ):
        result = await submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {**SET, "snapshot": NOTED}
    sent = applied.call_args.kwargs
    assert sent["scene"] == "Home Assistant - Push N°1"
    assert (sent["push_id"], sent["address"], sent["port"]) == (1179649, "192.0.2.20", 8123)
    assert sent["webhook_path"] == f"/api/webhook/{entry.data[CONF_WEBHOOK_ID]}"
    assert [element.key for element in sent["elements"]] == ["r1", "r2", "x0r3"]
    assert sent["previous"] == Created()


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


async def test_a_push_follows_six_lines_at_most(hass: HomeAssistant) -> None:
    """A push has one scene of twelve rules: a seventh line is refused on the form."""
    _, result = await start(hass)
    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    relays = offered(result, "x8r_relays")

    result = await submit(hass, result, {"relays": ["1"], "x8r_relays": relays})
    assert result["step_id"] == "elements"
    assert result["errors"] == {"base": "too_many"}
    assert result["description_placeholders"] == {"ticked": "9", "fits": "6", "max": "6"}

    result = await submit(hass, result, {"relays": ["1"], "x8r_relays": relays[:5]})
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"]["rules"] == "12"


async def test_one_more_push(hass: HomeAssistant) -> None:
    """A second push is added beside the first; it is not offered what the first follows."""
    entry, result = await start(hass, options={**SET, "snapshot": NOTED}, menu="setup")
    assert offered(result, "push_id") == [USED_PUSH]

    result = await submit(hass, result, {"push_id": USED_PUSH})
    result = await submit(hass, result, {})
    assert offered(result, "relays") == []
    assert "4259840:3" not in offered(result, "x8r_relays")

    result = await submit(hass, result, {"x8r_relays": ["4259840:4"]})
    with (
        patch(SNAPSHOT, AsyncMock(return_value=NOTED)) as snapshot,
        patch(APPLY, AsyncMock(return_value=Created((10,), (11, 12)))) as applied,
    ):
        result = await submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # The scenes and rules of the first push are not the user's: they are not noted.
    assert snapshot.call_args.args[1] == Created((7,), (8, 9))
    assert applied.call_args.kwargs["previous"] == Created()
    assert entry.options["pushes"] == {
        EMPTY_PUSH: GROUP,
        USED_PUSH: {
            "relays": [],
            "x8r_relays": ["4259840:4"],
            "pulses": [],
            "meter_pulses": [],
            "created_scenes": [10],
            "created_rules": [11, 12],
        },
    }


async def test_no_push_left_to_add(hass: HomeAssistant) -> None:
    """With every push of the device set, one more must be created on the device first."""
    options = {"pushes": {EMPTY_PUSH: GROUP, USED_PUSH: {"pulses": ["2"]}}}
    _, result = await start(hass, options=options, menu="setup")
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "no_free_push")


async def test_pulse_followed_elsewhere_is_not_offered(hass: HomeAssistant) -> None:
    """An input another push follows is not listed, wired to a counter or not."""
    options = {"pushes": {EMPTY_PUSH: {"pulses": ["2"], "meter_pulses": ["1"]}}}
    _, result = await start(hass, options=options, menu="setup")
    result = await submit(hass, result, {"push_id": USED_PUSH})
    result = await submit(hass, result, {})
    assert sorted(offered(result, "pulses") + offered(result, "meter_pulses")) == ["3", "4"]


async def test_previous_choice_is_shown_again(hass: HomeAssistant) -> None:
    """The push and the lines chosen before are ticked again, if they still exist."""
    options = {"pushes": {EMPTY_PUSH: {**CHOICE, "relays": ["2", "9"]}}}
    _, result = await start(hass, options=options, menu="push")
    # Only a push that is set can be changed.
    assert offered(result, "push_id") == [EMPTY_PUSH]

    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }
    assert suggested["relays"] == ["2"]
    assert suggested["x8r_relays"] == ["4259840:3"]


async def test_menu_before_a_first_setup(hass: HomeAssistant) -> None:
    """With only a note of the scenes, the menu offers to set the push, not to change it."""
    _, result = await start(hass, options={"snapshot": NOTED})
    assert result["menu_options"] == ["setup", "restore"]


async def test_first_setup_from_the_menu(hass: HomeAssistant) -> None:
    """Setting the push from the menu leads to the choice of the push."""
    _, result = await start(hass, options={"snapshot": NOTED}, menu="setup")
    assert result["step_id"] == "push"


async def test_menu_once_the_push_is_set(hass: HomeAssistant) -> None:
    """Once a push is set, the menu offers one more, a change, a removal and to restore."""
    _, result = await start(hass, options={**SET, "snapshot": NOTED})
    assert result["menu_options"] == ["setup", "push", "remove", "restore"]


async def test_too_many_lines_are_refused_before_writing(hass: HomeAssistant) -> None:
    """Lines that would not fit in the request of the push are counted on the form."""
    _, result = await start(hass)
    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    with patch("custom_components.gce_ecodevices3.config_flow.max_elements", return_value=1):
        result = await submit(hass, result, {"relays": ["1", "2"]})
        assert result["step_id"] == "elements"
        assert result["errors"] == {"base": "too_many"}
        assert result["description_placeholders"] == {"ticked": "2", "fits": "1", "max": "6"}

        result = await submit(hass, result, {"relays": ["1"]})
    assert result["step_id"] == "confirm"


async def test_vanished_push_cannot_be_changed(hass: HomeAssistant) -> None:
    """A push that no longer exists on the device is not offered; it can still be removed."""
    entry, result = await start(hass, options={"pushes": {"42": GROUP}}, menu="push")
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "push_gone")

    result = dict(await hass.config_entries.options.async_init(entry.entry_id))
    with patch_system_info(routes={PUSH_PATH: pushes()}):
        result = await submit(hass, result, {"next_step_id": "remove"})
    assert offered(result, "push_id") == ["42"]
    with patch(SNAPSHOT, AsyncMock(return_value=NOTED)), patch(REMOVE, AsyncMock()) as removed:
        result = await submit(hass, result, {"push_id": "42"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert removed.call_args.args[1] == Created((7,), (8, 9))
    assert entry.options == {"snapshot": NOTED}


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


async def confirm(hass: HomeAssistant, options: dict[str, Any] | None = None) -> tuple[Any, Any]:
    """Go to the last screen with one relay ticked."""
    entry, result = await start(hass, options=options, menu="push" if options else None)
    result = await submit(hass, result, {"push_id": EMPTY_PUSH})
    return entry, await submit(hass, result, {"relays": ["1"]})


@pytest.fixture
def noted() -> Any:
    """Note fixed scenes and rules instead of reading the device."""
    with patch(SNAPSHOT, AsyncMock(return_value=NOTED)) as snapshot:
        yield snapshot


@pytest.mark.usefixtures("noted")
async def test_new_choice_replaces_the_previous_one(hass: HomeAssistant) -> None:
    """What was created before is given, and the scenes of the user are noted first."""
    entry, result = await confirm(hass, SET)
    seen: list[Any] = []

    async def applied(*_: Any, **kwargs: Any) -> Created:
        seen.append((kwargs["previous"], kwargs["snapshot"], entry.options.get("snapshot")))
        return Created((10,), (11, 12))

    with patch(APPLY, applied):
        result = await submit(hass, result, {})

    # The note is saved before the first change is sent.
    assert seen == [(Created((7,), (8, 9)), NOTED, NOTED)]
    group = entry.options["pushes"][EMPTY_PUSH]
    assert (group["created_scenes"], group["created_rules"]) == ([10], [11, 12])
    assert group["relays"] == ["1"]
    assert entry.options["snapshot"] == NOTED


@pytest.mark.usefixtures("noted")
@pytest.mark.parametrize(
    ("left", "options"),
    [
        (Created(), {"snapshot": NOTED}),
        (
            Created((), (11,)),
            {
                "pushes": {EMPTY_PUSH: {**CHOICE, "created_scenes": [], "created_rules": [11]}},
                "snapshot": NOTED,
            },
        ),
    ],
)
async def test_device_refuses(hass: HomeAssistant, left: Created, options: dict[str, Any]) -> None:
    """A refusal ends the flow; only what is left on the device is remembered."""
    entry, result = await confirm(hass, SET)
    with patch(APPLY, AsyncMock(side_effect=PushSetupError("refused", left))):
        result = await submit(hass, result, {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "refused"
    assert entry.options == options


async def test_device_cannot_be_noted(hass: HomeAssistant) -> None:
    """Nothing is sent when the scenes of the user cannot be read first."""
    entry, result = await confirm(hass, SET)
    error = PushSetupError("cannot_connect", Created((7,), (8, 9)))
    with patch(SNAPSHOT, AsyncMock(side_effect=error)), patch(APPLY, AsyncMock()) as applied:
        result = await submit(hass, result, {})

    assert result["reason"] == "cannot_connect"
    applied.assert_not_called()
    assert entry.options == SET


@pytest.mark.usefixtures("noted")
async def test_remove(hass: HomeAssistant) -> None:
    """Removing forgets the choice once the device is cleaned."""
    entry, result = await start(hass, options=SET, menu="remove")
    assert result["step_id"] == "remove"
    assert offered(result, "push_id") == [EMPTY_PUSH]

    with patch(REMOVE, AsyncMock()) as removed:
        result = await submit(hass, result, {"push_id": EMPTY_PUSH})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert removed.call_args.args[1:] == (Created((7,), (8, 9)), NOTED)
    # The note of the scenes of the user is kept: it can still create them again.
    assert entry.options == {"snapshot": NOTED}


async def test_remove_cannot_note(hass: HomeAssistant) -> None:
    """Nothing is removed when the scenes of the user cannot be read first."""
    entry, result = await start(hass, options=SET, menu="remove")
    error = PushSetupError("cannot_connect")
    with patch(SNAPSHOT, AsyncMock(side_effect=error)), patch(REMOVE, AsyncMock()) as removed:
        result = await submit(hass, result, {"push_id": EMPTY_PUSH})

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "cannot_connect")
    removed.assert_not_called()
    assert entry.options == SET


@pytest.mark.usefixtures("noted")
async def test_remove_fails(hass: HomeAssistant) -> None:
    """A removal that fails keeps what was created in memory."""
    entry, result = await start(hass, options=SET, menu="remove")
    error = PushSetupError("cannot_connect", Created((7,), (8, 9)))
    with patch(REMOVE, AsyncMock(side_effect=error)):
        result = await submit(hass, result, {"push_id": EMPTY_PUSH})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"
    assert entry.options == {**SET, "snapshot": NOTED}


async def test_restore(hass: HomeAssistant) -> None:
    """What the device lost is counted, then created again and noted anew."""
    again = {"scenes": [[5, "Watering", [6], True]], "rules": []}
    with patch(MISSING, AsyncMock(return_value=(1, 2))):
        entry, result = await start(hass, options={"snapshot": NOTED}, menu="restore")
    assert result["step_id"] == "restore"
    assert result["description_placeholders"] == {"rules": "2", "scenes": "1"}

    with (
        patch(RESTORE, AsyncMock()) as restored,
        patch(SNAPSHOT, AsyncMock(return_value=again)),
    ):
        result = await submit(hass, result, {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert restored.call_args.args[1] == NOTED
    assert entry.options == {"snapshot": again}


async def test_nothing_to_restore(hass: HomeAssistant) -> None:
    """With everything still on the device, there is nothing to do."""
    with patch(MISSING, AsyncMock(return_value=(0, 0))):
        _, result = await start(hass, options={"snapshot": NOTED}, menu="restore")

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "nothing_missing")


async def test_restore_fails(hass: HomeAssistant) -> None:
    """A device that does not answer ends the flow."""
    with patch(MISSING, AsyncMock(side_effect=PushSetupError("cannot_connect"))):
        _, result = await start(hass, options={"snapshot": NOTED}, menu="restore")

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "cannot_connect")

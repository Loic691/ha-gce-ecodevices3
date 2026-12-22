"""Tests of what is written to the device so that it calls Home Assistant."""

from __future__ import annotations

from typing import Any, cast

import pytest

from custom_components.gce_ecodevices3 import push_setup
from custom_components.gce_ecodevices3.api import (
    EcoDevices3Client,
    EcoDevices3ConnectionError,
    EcoDevices3Error,
    EcoDevices3ResponseError,
)
from custom_components.gce_ecodevices3.models import Push, Rule, Scene
from custom_components.gce_ecodevices3.push_setup import (
    Created,
    Element,
    PushBefore,
    PushSetupError,
)

ED3 = 1245184
PUSH = 1179649
OTHER_PUSH = 1179650
BEFORE = PushBefore(PUSH, "192.0.2.99", 8080, "/old?x=1")
TARGET = 150995072
WEBHOOK = "/api/webhook/abc"
OPTIONS = {
    "relays": ["1", "2"],
    "pulses": ["3"],
    "meter_pulses": ["1"],
    "x8r_relays": ["4259840:3", "4259841:8"],
}


class FakeDevice:
    """A device that keeps scenes and rules, and can fail on a chosen call."""

    def __init__(self) -> None:
        """Start with one push, one scene and one rule made by the user."""
        self.pushes = [
            Push(PUSH, "Push N°1", "192.0.2.99", 8080, "GET"),
            Push(OTHER_PUSH, "Push N°2", None, None, "GET"),
        ]
        self.scenes = {10551296: Scene(10551296, "Watering", (10616832,), is_enabled=True)}
        self.rules = {
            10616832: Rule(10616832, "Rule N°0", (159383584,), (1, 209715200), is_enabled=True)
        }
        self.push: dict[str, Any] = {}
        self.uris: dict[int, str] = {PUSH: "/old?x=1", OTHER_PUSH: ""}
        self.truncate = False
        self.fail: dict[str, EcoDevices3Error] = {}
        self.fail_after: dict[str, int] = {}
        self._next = 10616900

    def _check(self, call: str) -> None:
        left = self.fail_after.get(call, 0)
        if left:
            self.fail_after[call] = left - 1
            return
        if call in self.fail:
            raise self.fail[call]

    async def async_get_pushes(self) -> tuple[Push, ...]:
        """Return the pushes."""
        self._check("get_pushes")
        return tuple(self.pushes)

    async def async_get_scenes(self) -> tuple[Scene, ...]:
        """Return the scenes."""
        self._check("get_scenes")
        return tuple(self.scenes.values())

    async def async_get_rules(self) -> tuple[Rule, ...]:
        """Return the rules."""
        return tuple(self.rules.values())

    async def async_get_push_request(self, push_id: int) -> str | None:
        """Return the request of a push."""
        self._check("get_push_request")
        return self.uris[push_id] or None

    async def async_set_push(self, push_id: int, *, address: str, port: int, uri: str) -> None:
        """Keep what the push was set to."""
        self._check("set_push")
        self.push = {"id": push_id, "address": address, "port": port, "uri": uri}
        self.uris[push_id] = uri[:20] if self.truncate else uri
        self.pushes = [
            Push(push_id, push.name, address or None, port, push.method)
            if push.object_id == push_id
            else push
            for push in self.pushes
        ]

    async def async_create_rule(self, name: str, inputs: Any, outputs: Any) -> int:
        """Create a rule."""
        self._check("create_rule")
        self._next += 1
        self.rules[self._next] = Rule(
            self._next, name, tuple(inputs), tuple(outputs), is_enabled=True
        )
        return self._next

    async def async_create_scene(self, name: str) -> int:
        """Create an empty scene."""
        self._check("create_scene")
        self._next += 1
        self.scenes[self._next] = Scene(self._next, name, (), is_enabled=True)
        return self._next

    async def async_set_scene_rules(self, scene_id: int, rule_ids: Any) -> None:
        """Fill a scene."""
        self._check("set_scene_rules")
        scene = self.scenes[scene_id]
        self.scenes[scene_id] = Scene(
            scene_id, scene.name, tuple(rule_ids), is_enabled=scene.is_enabled
        )

    async def async_delete_rule(self, rule_id: int) -> None:
        """Delete a rule."""
        self._check("delete_rule")
        del self.rules[rule_id]

    async def async_delete_scene(self, scene_id: int) -> None:
        """Delete a scene."""
        del self.scenes[scene_id]


@pytest.fixture
def device() -> FakeDevice:
    """Provide a fake device."""
    return FakeDevice()


async def apply(
    device: FakeDevice,
    elements: tuple[Element, ...],
    previous: Created | None = None,
    push_id: int = PUSH,
) -> Created:
    """Set the fake device for some elements."""
    return await push_setup.async_apply(
        cast("EcoDevices3Client", device),
        push_id=push_id,
        address="192.0.2.20",
        port=8123,
        webhook_path=WEBHOOK,
        elements=elements,
        previous=previous or Created(),
    )


def test_elements_of_options() -> None:
    """Each ticked line gets a short name and the source of its state."""
    assert push_setup.elements_of(OPTIONS, ED3) == (
        Element("r1", 159383584),
        Element("r2", 159383585),
        Element("p3", 159383578),
        Element("p1", 159383576),
        Element("x0r3", 545259538),
        Element("x1r8", 545259671),
    )
    assert push_setup.elements_of(OPTIONS, None) == (
        Element("x0r3", 545259538),
        Element("x1r8", 545259671),
    )


def test_push_uri_and_scene_count() -> None:
    """The push names every value; six elements fit in a scene."""
    elements = push_setup.elements_of({"relays": ["1", "2"]}, ED3)
    assert push_setup.push_uri(WEBHOOK, elements) == f"{WEBHOOK}?r1=$159383584$&r2=$159383585$"
    assert push_setup.push_uri(WEBHOOK, ()) == WEBHOOK
    assert [push_setup.scene_count(count) for count in (1, 6, 7, 12, 13)] == [1, 1, 2, 2, 3]


def test_created_round_trip() -> None:
    """What was created is remembered in the options of the entry."""
    for created in (Created((1, 2), (3, 4, 5)), Created((1,), (2,), BEFORE), Created()):
        assert Created.from_options(created.as_options()) == created
    assert Created.from_options({}) == Created()
    assert not Created()
    assert Created(before=BEFORE)


async def test_apply(device: FakeDevice) -> None:
    """Two rules per element send the push; the rest of the device is untouched."""
    created = await apply(device, push_setup.elements_of({"relays": ["1", "2"]}, ED3))

    assert device.push == {
        "id": PUSH,
        "address": "192.0.2.20",
        "port": 8123,
        "uri": f"{WEBHOOK}?r1=$159383584$&r2=$159383585$",
    }
    assert len(created.scene_ids) == 1
    assert len(created.rule_ids) == 4
    assert created.before == BEFORE
    scene = device.scenes[created.scene_ids[0]]
    assert (scene.name, scene.rule_ids) == ("Home Assistant", created.rule_ids)
    assert [
        (rule.name, rule.inputs, rule.outputs)
        for rule in (device.rules[rule_id] for rule_id in created.rule_ids)
    ] == [
        ("HA r1 on", (159383584,), (1, TARGET)),
        ("HA r1 off", (1, 159383584), (1, TARGET)),
        ("HA r2 on", (159383585,), (1, TARGET)),
        ("HA r2 off", (1, 159383585), (1, TARGET)),
    ]
    assert 10551296 in device.scenes
    assert 10616832 in device.rules


async def test_apply_many_elements(device: FakeDevice) -> None:
    """More than six elements are spread over several scenes."""
    options = {"relays": ["1"], "x8r_relays": [f"4259840:{n}" for n in range(1, 9)]}
    created = await apply(device, push_setup.elements_of(options, ED3))

    names = [device.scenes[scene_id].name for scene_id in created.scene_ids]
    sizes = [len(device.scenes[scene_id].rule_ids) for scene_id in created.scene_ids]
    assert names == ["Home Assistant", "Home Assistant 2"]
    assert sizes == [12, 6]


async def test_apply_again_replaces(device: FakeDevice) -> None:
    """A new choice removes what the previous one created."""
    first = await apply(device, push_setup.elements_of({"relays": ["1", "2"]}, ED3))
    second = await apply(device, push_setup.elements_of({"relays": ["2"]}, ED3), first)

    assert set(device.scenes) == {10551296, *second.scene_ids}
    assert set(device.rules) == {10616832, *second.rule_ids}


async def test_remove_only_what_was_created(device: FakeDevice) -> None:
    """What the user changed or reused is never deleted."""
    created = await apply(device, push_setup.elements_of({"relays": ["1", "2"]}, ED3))
    scene_id = created.scene_ids[0]
    renamed, kept = created.rule_ids[0], created.rule_ids[1]
    rule = device.rules[renamed]
    device.rules[renamed] = Rule(renamed, "Mine now", rule.inputs, rule.outputs, is_enabled=True)
    # The user added one of their own rules to the scene.
    device.scenes[scene_id] = Scene(
        scene_id, "Home Assistant", (*created.rule_ids, 10616832), is_enabled=True
    )

    await push_setup.async_remove(
        cast("EcoDevices3Client", device), Created((scene_id, 999), (*created.rule_ids, 998))
    )

    assert set(device.rules) == {10616832, renamed}
    assert kept not in device.rules
    assert set(device.scenes) == {10551296, scene_id}


async def test_remove_renamed_scene_is_kept(device: FakeDevice) -> None:
    """A scene that no longer has its name is left alone."""
    created = await apply(device, push_setup.elements_of({"relays": ["1"]}, ED3))
    scene_id = created.scene_ids[0]
    device.scenes[scene_id] = Scene(scene_id, "Mine", created.rule_ids, is_enabled=True)

    await push_setup.async_remove(cast("EcoDevices3Client", device), created)

    assert scene_id in device.scenes
    assert set(device.rules) == {10616832}
    # The push is as it was before.
    assert device.push == {"id": PUSH, "address": "192.0.2.99", "port": 8080, "uri": "/old?x=1"}


async def test_remove_nothing_asks_nothing(device: FakeDevice) -> None:
    """With nothing to remove, the device is not even read."""
    device.fail["get_scenes"] = EcoDevices3ConnectionError("x")
    await push_setup.async_remove(cast("EcoDevices3Client", device), Created())


async def test_push_gone(device: FakeDevice) -> None:
    """Nothing is written when the push no longer exists."""
    device.pushes = []
    with pytest.raises(PushSetupError) as raised:
        await apply(device, push_setup.elements_of({"relays": ["1"]}, ED3))

    assert raised.value.reason == "push_gone"
    assert device.push == {}
    assert len(device.rules) == 1


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (EcoDevices3ConnectionError("x"), "cannot_connect"),
        (EcoDevices3ResponseError("x"), "refused"),
    ],
)
async def test_pushes_cannot_be_read(
    device: FakeDevice, error: EcoDevices3Error, reason: str
) -> None:
    """A device that does not answer is told apart from one that refuses."""
    device.fail["get_pushes"] = error
    previous = Created((1,), (2,))
    with pytest.raises(PushSetupError) as raised:
        await apply(device, (), previous)

    assert (raised.value.reason, raised.value.left) == (reason, previous)


@pytest.mark.parametrize("call", ["set_push", "create_rule", "create_scene", "set_scene_rules"])
async def test_refused_step_is_undone(device: FakeDevice, call: str) -> None:
    """When a step is refused, what was just created is removed again."""
    device.fail[call] = EcoDevices3ResponseError("x")
    device.fail_after[call] = 1 if call == "create_rule" else 0
    with pytest.raises(PushSetupError) as raised:
        await apply(device, push_setup.elements_of({"relays": ["1"]}, ED3))

    assert (raised.value.reason, raised.value.left) == ("refused", Created())
    assert set(device.scenes) == {10551296}
    assert set(device.rules) == {10616832}
    assert device.uris[PUSH] == "/old?x=1"


async def test_refused_step_that_cannot_be_undone(device: FakeDevice) -> None:
    """What could not be removed is reported, to be remembered."""
    device.fail["create_scene"] = EcoDevices3ResponseError("x")
    device.fail["delete_rule"] = EcoDevices3ConnectionError("x")
    with pytest.raises(PushSetupError) as raised:
        await apply(device, push_setup.elements_of({"relays": ["1"]}, ED3))

    assert raised.value.reason == "refused"
    assert raised.value.left.scene_ids == ()
    assert raised.value.left.before == BEFORE
    assert set(raised.value.left.rule_ids) == set(device.rules) - {10616832}


async def test_remove_fails(device: FakeDevice) -> None:
    """A removal the device does not answer keeps what was created in memory."""
    created = await apply(device, push_setup.elements_of({"relays": ["1"]}, ED3))
    device.fail["get_scenes"] = EcoDevices3ConnectionError("x")
    with pytest.raises(PushSetupError) as raised:
        await push_setup.async_remove(cast("EcoDevices3Client", device), created)

    assert (raised.value.reason, raised.value.left) == ("cannot_connect", created)


async def test_request_not_kept_by_the_device(device: FakeDevice) -> None:
    """A request the device cut short is undone: it would call a wrong address."""
    device.truncate = True
    with pytest.raises(PushSetupError) as raised:
        await apply(device, push_setup.elements_of({"relays": ["1"]}, ED3))

    assert (raised.value.reason, raised.value.left) == ("refused", Created())
    assert len(device.rules) == 1


async def test_same_push_keeps_its_first_memory(device: FakeDevice) -> None:
    """Choosing again does not take the settings of Home Assistant for the old ones."""
    first = await apply(device, push_setup.elements_of({"relays": ["1"]}, ED3))
    second = await apply(device, push_setup.elements_of({"relays": ["2"]}, ED3), first)

    assert second.before == BEFORE


async def test_other_push_puts_the_first_one_back(device: FakeDevice) -> None:
    """Changing push gives the first one its settings back and remembers the new one."""
    first = await apply(device, push_setup.elements_of({"relays": ["1"]}, ED3))
    second = await apply(
        device, push_setup.elements_of({"relays": ["1"]}, ED3), first, push_id=OTHER_PUSH
    )

    assert device.uris[PUSH] == "/old?x=1"
    assert second.before == PushBefore(OTHER_PUSH, "", 80, "")
    assert device.uris[OTHER_PUSH].startswith(WEBHOOK)


async def test_earlier_setup_without_memory(device: FakeDevice) -> None:
    """A push changed before anything was remembered is not taken as its old self."""
    first = await apply(device, push_setup.elements_of({"relays": ["1"]}, ED3))
    forgotten = Created(first.scene_ids, first.rule_ids)
    second = await apply(device, push_setup.elements_of({"relays": ["2"]}, ED3), forgotten)

    assert second.before is None


async def test_vanished_push_is_not_put_back(device: FakeDevice) -> None:
    """A push deleted by the user is not written to when removing."""
    created = await apply(device, push_setup.elements_of({"relays": ["1"]}, ED3))
    device.pushes = []
    device.push = {}

    await push_setup.async_remove(cast("EcoDevices3Client", device), created)

    assert device.push == {}


async def test_previous_setup_cannot_be_removed(device: FakeDevice) -> None:
    """Nothing new is written when the previous setup cannot be removed."""
    first = await apply(device, push_setup.elements_of({"relays": ["1"]}, ED3))
    device.fail["delete_rule"] = EcoDevices3ConnectionError("x")
    with pytest.raises(PushSetupError) as raised:
        await apply(device, push_setup.elements_of({"relays": ["2"]}, ED3), first)

    assert (raised.value.reason, raised.value.left) == ("cannot_connect", first)

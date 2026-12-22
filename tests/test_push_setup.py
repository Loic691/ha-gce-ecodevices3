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
    Snapshot,
)

ED3 = 1245184
PUSH = 1179649
OTHER_PUSH = 1179650
BEFORE = PushBefore(PUSH, "192.0.2.99", 8080, "/old?x=1")
TARGET = 150995072
WEBHOOK = "/api/webhook/abc"
USER_SCENE = 10551296
USER_RULE = 10616832
OPTIONS = {
    "relays": ["1", "2"],
    "pulses": ["3"],
    "meter_pulses": ["1"],
    "x8r_relays": ["4259840:3", "4259841:8"],
}


@pytest.fixture(autouse=True)
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not wait between two changes."""
    monkeypatch.setattr(push_setup, "WRITE_PAUSE", 0)


class FakeDevice:
    """A device that keeps scenes and rules, and can fail or lose things on a chosen call."""

    def __init__(self) -> None:
        """Start with two pushes, and one scene and one rule made by the user."""
        self.pushes = [
            Push(PUSH, "Push N°1", "192.0.2.99", 8080, "GET"),
            Push(OTHER_PUSH, "Push N°2", None, None, "GET"),
        ]
        self.scenes = {USER_SCENE: Scene(USER_SCENE, "Watering", (USER_RULE,), is_enabled=True)}
        self.rules = {
            USER_RULE: Rule(USER_RULE, "Rule N°0", (159383584,), (1, 209715200), is_enabled=True)
        }
        self.uris: dict[int, str] = {PUSH: "/old?x=1", OTHER_PUSH: ""}
        self.truncate = False
        self.fail: dict[str, EcoDevices3Error] = {}
        self.fail_after: dict[str, int] = {}
        self.lose_user_scene_on: str | None = None
        self.log: list[tuple[Any, ...]] = []
        """Every change, in the order it was sent."""
        self._next = 10616900

    def _write(self, call: str, *details: Any) -> None:
        left = self.fail_after.get(call, 0)
        if left:
            self.fail_after[call] = left - 1
        elif call in self.fail:
            raise self.fail[call]
        # A rule is never deleted while a scene still names it.
        if call == "delete_rule":
            assert all(details[0] not in scene.rule_ids for scene in self.scenes.values())
        if call == "delete_scene":
            assert not self.scenes[details[0]].rule_ids
        self.log.append((call, *details))
        if self.lose_user_scene_on == call:
            del self.scenes[USER_SCENE]

    def calls(self) -> list[str]:
        """Return the names of the changes sent so far."""
        return [entry[0] for entry in self.log]

    async def async_get_pushes(self) -> tuple[Push, ...]:
        """Return the pushes."""
        if "get_pushes" in self.fail:
            raise self.fail["get_pushes"]
        return tuple(self.pushes)

    async def async_get_scenes(self) -> tuple[Scene, ...]:
        """Return the scenes."""
        if "get_scenes" in self.fail:
            raise self.fail["get_scenes"]
        return tuple(self.scenes.values())

    async def async_get_rules(self) -> tuple[Rule, ...]:
        """Return the rules."""
        return tuple(self.rules.values())

    async def async_get_push_request(self, push_id: int) -> str | None:
        """Return the request of a push."""
        return self.uris[push_id] or None

    async def async_set_push(self, push_id: int, *, address: str, port: int, uri: str) -> None:
        """Keep what the push was set to."""
        self._write("set_push", push_id, address, port, uri)
        self.uris[push_id] = uri[:20] if self.truncate else uri
        self.pushes = [
            Push(push_id, push.name, address or None, port, push.method)
            if push.object_id == push_id
            else push
            for push in self.pushes
        ]

    async def async_create_rule(self, name: str, inputs: Any, outputs: Any) -> int:
        """Create a rule."""
        self._write("create_rule", name)
        self._next += 1
        self.rules[self._next] = Rule(
            self._next, name, tuple(inputs), tuple(outputs), is_enabled=True
        )
        return self._next

    async def async_create_scene(self, name: str) -> int:
        """Create an empty scene."""
        self._write("create_scene", name)
        self._next += 1
        self.scenes[self._next] = Scene(self._next, name, (), is_enabled=True)
        return self._next

    async def async_set_scene_rules(self, scene_id: int, rule_ids: Any) -> None:
        """Fill a scene."""
        self._write("set_scene_rules", scene_id, tuple(rule_ids))
        if scene_id in self.scenes:
            scene = self.scenes[scene_id]
            self.scenes[scene_id] = Scene(
                scene_id, scene.name, tuple(rule_ids), is_enabled=scene.is_enabled
            )

    async def async_delete_rule(self, rule_id: int) -> None:
        """Delete a rule."""
        self._write("delete_rule", rule_id)
        del self.rules[rule_id]

    async def async_delete_scene(self, scene_id: int) -> None:
        """Delete a scene."""
        self._write("delete_scene", scene_id)
        del self.scenes[scene_id]


@pytest.fixture
def device() -> FakeDevice:
    """Provide a fake device."""
    return FakeDevice()


def client_of(device: FakeDevice) -> EcoDevices3Client:
    """Pass the fake device where a client is expected."""
    return cast("EcoDevices3Client", device)


async def snapshot_of(device: FakeDevice, created: Created | None = None) -> Snapshot:
    """Note what is not from the integration on the fake device."""
    return await push_setup.async_snapshot(client_of(device), created or Created())


async def apply(
    device: FakeDevice,
    options: dict[str, Any],
    previous: Created | None = None,
    push_id: int = PUSH,
    scene: str = push_setup.SCENE_NAME,
) -> Created:
    """Set the fake device for some options."""
    previous = previous or Created()
    return await push_setup.async_apply(
        client_of(device),
        push_id=push_id,
        address="192.0.2.20",
        port=8123,
        webhook_path=WEBHOOK,
        elements=push_setup.elements_of(options, ED3),
        previous=previous,
        snapshot=await snapshot_of(device, previous),
        scene=scene,
    )


async def remove(device: FakeDevice, created: Created) -> Created:
    """Remove what was set on the fake device."""
    return await push_setup.async_remove(
        client_of(device), created, await snapshot_of(device, created)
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


def test_push_uri_and_scene_name() -> None:
    """The push names each state it sends; its scene is named after it."""
    elements = push_setup.elements_of({"relays": ["1", "2"]}, ED3)
    assert push_setup.push_uri(WEBHOOK, elements) == f"{WEBHOOK}?r1=$159383584$&r2=$159383585$"
    assert push_setup.push_uri(WEBHOOK, ()) == WEBHOOK
    assert push_setup.scene_name("Garden", PUSH) == "HA Garden"
    assert push_setup.scene_name(None, PUSH) == f"HA {PUSH}"
    # A long name is cut, never in the middle of a character.
    assert push_setup.scene_name("é" * 40, PUSH) == "HA " + "é" * 10


async def test_what_is_set_is_read_on_the_device(device: FakeDevice) -> None:
    """Nothing is remembered: the scene, the rules and the lines of a push are found again."""
    options = {"relays": ["2"], "pulses": ["3"], "x8r_relays": ["4259840:3"]}
    created = await apply(device, options)
    scenes, rules = tuple(device.scenes.values()), tuple(device.rules.values())

    found = push_setup.created_for(scenes, rules, PUSH, "Push N°1")
    assert (set(found.scene_ids), set(found.rule_ids)) == (
        set(created.scene_ids),
        set(created.rule_ids),
    )
    # The rule and the scene of the user are not the ones of the integration.
    assert USER_RULE not in found.rule_ids
    assert USER_SCENE not in found.scene_ids
    assert push_setup.created_for(scenes, rules, OTHER_PUSH, "Push N°2") == Created()

    sources = push_setup.sources_of(
        {"relays": ["1", "2"], "pulses": ["3"], "meter_pulses": ["1"], "x8r_relays": ["4259840:3"]},
        ED3,
    )
    followed, sound = push_setup.followed_on_device(scenes, rules, found, sources)
    assert sound
    assert followed == {
        "relays": ["2"],
        "x8r_relays": ["4259840:3"],
        "pulses": ["3"],
        "meter_pulses": [],
    }


async def test_unsound_setup_is_told(device: FakeDevice) -> None:
    """A rule out of the scene, a missing rule or a second scene: the setup is not sound."""
    created = await apply(device, {"relays": ["1", "2"]})
    sources = push_setup.sources_of({"relays": ["1", "2"]}, ED3)
    scene_id = created.scene_ids[0]

    def read() -> tuple[dict[str, list[str]], bool]:
        scenes, rules = tuple(device.scenes.values()), tuple(device.rules.values())
        found = push_setup.created_for(scenes, rules, PUSH, "Push N°1")
        return push_setup.followed_on_device(scenes, rules, found, sources)

    assert read()[1]
    # A rule out of its scene, as after a setup that stopped half-way.
    await device.async_set_scene_rules(scene_id, list(created.rule_ids[:3]))
    followed, sound = read()
    assert (followed["relays"], sound) == (["1", "2"], False)
    # A rule deleted by hand: the line has one rule left.
    await device.async_delete_rule(created.rule_ids[3])
    followed, sound = read()
    assert (followed["relays"], sound) == (["1", "2"], False)
    # An empty scene bearing the name of the scene of the push is one of its own.
    await device.async_create_scene("HA Push N°1")
    scenes, rules = tuple(device.scenes.values()), tuple(device.rules.values())
    assert len(push_setup.created_for(scenes, rules, PUSH, "Push N°1").scene_ids) == 2
    # A rule on something the device no longer has is not sound either.
    assert not push_setup.followed_on_device(
        scenes, rules, push_setup.created_for(scenes, rules, PUSH, "Push N°1"), {}
    )[1]


def test_pushed_states() -> None:
    """Only the states the device writes as ON or OFF are read from a call."""
    assert push_setup.pushed_states({"r1": "ON", "p2": "off", "pw": "-13.01", "x": ""}) == {
        "r1": True,
        "p2": False,
    }
    assert push_setup.pushed_states({}) == {}


def test_max_elements() -> None:
    """One scene holds six lines, and the request 255 characters: what fits is counted."""
    every = {
        "relays": ["1", "2"],
        "pulses": ["1", "2", "3", "4"],
        "x8r_relays": [f"4259840:{number}" for number in range(1, 9)],
    }
    elements = push_setup.elements_of(every, ED3)
    path = "/api/webhook/" + "a" * 64
    assert len(elements) == 14
    assert push_setup.max_elements(path, elements) == push_setup.MAX_ELEMENTS == 6
    assert push_setup.max_elements(path, elements[:2]) == 2
    # Six states with their names take 86 characters after the address of the webhook.
    long = "/" + "a" * 170
    assert push_setup.max_elements(long, elements) == 5
    assert len(push_setup.push_uri(long, elements[:5])) <= push_setup.MAX_REQUEST
    assert len(push_setup.push_uri(long, elements[:6])) > push_setup.MAX_REQUEST
    assert push_setup.max_elements("/" + "a" * 300, elements) == 0


async def test_request_too_long_is_not_sent(device: FakeDevice) -> None:
    """A request the device would refuse is known before anything is written."""
    previous = Created((1,), (2,))
    with pytest.raises(PushSetupError) as raised:
        await push_setup.async_apply(
            client_of(device),
            push_id=PUSH,
            address="192.0.2.20",
            port=8123,
            webhook_path="/" + "a" * 250,
            elements=push_setup.elements_of({"relays": ["1"]}, ED3),
            previous=previous,
            snapshot={"scenes": [], "rules": []},
        )
    assert (raised.value.reason, raised.value.left) == ("too_long", previous)
    assert device.log == []


async def test_refused_push_leaves_nothing_to_put_back(device: FakeDevice) -> None:
    """A push the device refused to change is as it was: nothing is remembered."""
    device.fail["set_push"] = EcoDevices3ResponseError("x")
    with pytest.raises(PushSetupError) as raised:
        await apply(device, {"relays": ["1"]})
    assert (raised.value.reason, raised.value.left) == ("refused", Created())

    # A device that stopped answering may have changed it: the push is remembered.
    device.fail["set_push"] = EcoDevices3ConnectionError("x")
    with pytest.raises(PushSetupError) as raised:
        await apply(device, {"relays": ["1"]})
    left = raised.value.left
    assert (raised.value.reason, left.before, left.rule_ids) == ("cannot_connect", BEFORE, ())
    assert len(left.scene_ids) == 1


async def test_refused_push_keeps_an_older_memory(device: FakeDevice) -> None:
    """A refusal does not forget what an earlier setup remembered of the push."""
    first = await apply(device, {"relays": ["1"]})
    device.fail["set_push"] = EcoDevices3ResponseError("x")
    with pytest.raises(PushSetupError) as raised:
        await apply(device, {"relays": ["1", "2"]}, first)
    assert (raised.value.reason, raised.value.left) == ("refused", first)


async def test_apply(device: FakeDevice) -> None:
    """Two rules per element send the push; the rest of the device is untouched."""
    created = await apply(device, {"relays": ["1", "2"]})

    assert device.log[1] == (
        "set_push",
        PUSH,
        "192.0.2.20",
        8123,
        f"{WEBHOOK}?r1=$159383584$&r2=$159383585$",
    )
    # Each pair of rules is put in the scene as soon as it exists.
    # The scene comes first, then the push, then each pair of rules, put in the scene at once.
    assert device.calls() == [
        "create_scene",
        "set_push",
        "create_rule",
        "create_rule",
        "set_scene_rules",
        "create_rule",
        "create_rule",
        "set_scene_rules",
    ]
    assert len(created.scene_ids) == 1
    assert created.before == BEFORE
    scene = device.scenes[created.scene_ids[0]]
    assert (scene.name, scene.rule_ids) == ("HA", created.rule_ids)
    assert [
        (rule.name, rule.inputs, rule.outputs)
        for rule in (device.rules[rule_id] for rule_id in created.rule_ids)
    ] == [
        ("HA r1 on", (159383584,), (1, TARGET)),
        ("HA r1 off", (1, 159383584), (1, TARGET)),
        ("HA r2 on", (159383585,), (1, TARGET)),
        ("HA r2 off", (1, 159383585), (1, TARGET)),
    ]
    assert USER_SCENE in device.scenes
    assert USER_RULE in device.rules


async def test_apply_six_elements_fill_one_scene(device: FakeDevice) -> None:
    """Six elements fill the one scene of the push, named as asked."""
    options = {"relays": ["1"], "x8r_relays": [f"4259840:{n}" for n in range(1, 6)]}
    created = await apply(device, options, scene="HA Garden")

    names = [device.scenes[scene_id].name for scene_id in created.scene_ids]
    sizes = [len(device.scenes[scene_id].rule_ids) for scene_id in created.scene_ids]
    assert names == ["HA Garden"]
    assert sizes == [12]


async def test_more_than_one_scene_is_not_sent(device: FakeDevice) -> None:
    """A push has one scene: a seventh element is refused before anything is written."""
    options = {"relays": ["1"], "x8r_relays": [f"4259840:{n}" for n in range(1, 7)]}
    with pytest.raises(PushSetupError) as raised:
        await apply(device, options)
    assert (raised.value.reason, raised.value.left) == ("too_many", Created())
    assert device.log == []


async def test_adding_an_element_deletes_nothing(device: FakeDevice) -> None:
    """Rules that are already right are kept: only what is new is written."""
    first = await apply(device, {"relays": ["1", "2"]})
    device.log.clear()
    second = await apply(device, {"relays": ["1", "2"], "pulses": ["3"]}, first)

    assert device.calls() == ["set_push", "create_rule", "create_rule", "set_scene_rules"]
    assert second.scene_ids == first.scene_ids
    assert second.rule_ids[:4] == first.rule_ids
    assert len(device.scenes[second.scene_ids[0]].rule_ids) == 6


async def test_removing_an_element_empties_the_scene_first(device: FakeDevice) -> None:
    """A rule leaves its scene before it is deleted; the fake device checks the order."""
    first = await apply(device, {"relays": ["1", "2"]})
    device.log.clear()
    second = await apply(device, {"relays": ["2"]}, first)

    assert device.calls() == ["set_scene_rules", "delete_rule", "delete_rule", "set_push"]
    assert second.scene_ids == first.scene_ids
    assert second.rule_ids == first.rule_ids[2:]
    assert set(device.rules) == {USER_RULE, *second.rule_ids}


async def test_same_choice_writes_only_the_push(device: FakeDevice) -> None:
    """Choosing the same again does not touch scenes or rules."""
    first = await apply(device, {"relays": ["1"]})
    device.log.clear()
    second = await apply(device, {"relays": ["1"]}, first)

    assert device.calls() == ["set_push"]
    assert second == first


async def test_remove(device: FakeDevice) -> None:
    """Removing empties the scene, deletes rules then the scene, and puts the push back."""
    created = await apply(device, {"relays": ["1"]})
    device.log.clear()

    left = await remove(device, created)

    assert device.calls() == [
        "set_scene_rules",
        "delete_rule",
        "delete_rule",
        "delete_scene",
        "set_push",
    ]
    assert device.log[-1] == ("set_push", PUSH, "192.0.2.99", 8080, "/old?x=1")
    assert left == Created()
    assert set(device.scenes) == {USER_SCENE}
    assert set(device.rules) == {USER_RULE}


async def test_remove_only_what_was_created(device: FakeDevice) -> None:
    """What the user renamed, or added to a scene of the integration, is kept."""
    created = await apply(device, {"relays": ["1", "2"]})
    scene_id = created.scene_ids[0]
    renamed = created.rule_ids[0]
    rule = device.rules[renamed]
    device.rules[renamed] = Rule(renamed, "Mine now", rule.inputs, rule.outputs, is_enabled=True)
    # The user added one of their own rules to the scene.
    device.scenes[scene_id] = Scene(scene_id, "HA", (*created.rule_ids, USER_RULE), is_enabled=True)
    remembered = Created((scene_id, 999), (*created.rule_ids, 998), created.before)

    left = await remove(device, remembered)

    assert set(device.rules) == {USER_RULE, renamed}
    assert device.scenes[scene_id].rule_ids == (renamed, USER_RULE)
    assert left == Created((scene_id,), ())


async def test_renamed_scene_is_kept(device: FakeDevice) -> None:
    """A scene that no longer has its name is left alone, with its rules."""
    created = await apply(device, {"relays": ["1"]})
    scene_id = created.scene_ids[0]
    device.scenes[scene_id] = Scene(scene_id, "Mine", created.rule_ids, is_enabled=True)
    device.log.clear()

    left = await remove(device, created)

    assert device.calls() == ["set_push"]
    assert left == Created()
    assert device.scenes[scene_id].rule_ids == created.rule_ids
    assert set(created.rule_ids) <= set(device.rules)


async def test_user_scene_lost_stops_everything(device: FakeDevice) -> None:
    """When a scene of the user disappears, nothing more is written."""
    device.lose_user_scene_on = "create_rule"
    with pytest.raises(PushSetupError) as raised:
        await apply(device, {"relays": ["1", "2"]})

    assert raised.value.reason == "others_changed"
    assert device.calls() == ["create_scene", "set_push", "create_rule"]
    # The rule created just before is remembered, to be removed later.
    assert len(raised.value.left.rule_ids) == 1
    assert raised.value.left.before == BEFORE


async def test_user_scene_already_different_writes_nothing(device: FakeDevice) -> None:
    """A device that no longer matches what was noted is not written to."""
    snapshot = await snapshot_of(device)
    device.scenes[USER_SCENE] = Scene(USER_SCENE, "Watering", (), is_enabled=True)
    with pytest.raises(PushSetupError) as raised:
        await push_setup.async_remove(client_of(device), Created((1,), (2,)), snapshot)

    assert raised.value.reason == "others_changed"
    assert device.log == []


async def test_user_rule_changed_stops(device: FakeDevice) -> None:
    """A rule of the user that changed stops everything too."""
    snapshot = await snapshot_of(device)
    del device.rules[USER_RULE]
    with pytest.raises(PushSetupError) as raised:
        await push_setup.async_remove(client_of(device), Created(), snapshot)

    assert raised.value.reason == "others_changed"


async def test_push_gone(device: FakeDevice) -> None:
    """Nothing is written when the push no longer exists."""
    device.pushes = []
    with pytest.raises(PushSetupError) as raised:
        await apply(device, {"relays": ["1"]})

    assert raised.value.reason == "push_gone"
    assert device.log == []


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (EcoDevices3ConnectionError("x"), "cannot_connect"),
        (EcoDevices3ResponseError("x"), "refused"),
    ],
)
async def test_device_cannot_be_read(
    device: FakeDevice, error: EcoDevices3Error, reason: str
) -> None:
    """A device that does not answer is told apart from one that refuses."""
    previous = Created((1,), (2,))
    device.fail["get_scenes"] = error
    with pytest.raises(PushSetupError) as raised:
        await push_setup.async_snapshot(client_of(device), previous)
    assert (raised.value.reason, raised.value.left) == (reason, previous)


@pytest.mark.parametrize("call", ["set_push", "create_rule", "create_scene", "set_scene_rules"])
async def test_refused_step_stops_as_it_is(device: FakeDevice, call: str) -> None:
    """When a step is refused, nothing more is sent and what exists is reported."""
    device.fail[call] = EcoDevices3ResponseError("x")
    device.fail_after[call] = 1 if call == "create_rule" else 0
    with pytest.raises(PushSetupError) as raised:
        await apply(device, {"relays": ["1"]})

    left = raised.value.left
    assert raised.value.reason == "refused"
    assert set(left.rule_ids) == set(device.rules) - {USER_RULE}
    assert set(left.scene_ids) == set(device.scenes) - {USER_SCENE}
    assert USER_SCENE in device.scenes


async def test_refused_scene_writes_nothing_else(device: FakeDevice) -> None:
    """The scene is created first: when the device refuses it, nothing else was sent."""
    device.fail["create_scene"] = EcoDevices3ResponseError("x")
    with pytest.raises(PushSetupError) as raised:
        await apply(device, {"relays": ["1", "2"]})

    assert (raised.value.reason, raised.value.left) == ("refused", Created())
    assert device.log == []
    assert device.uris[PUSH] == "/old?x=1"


async def test_first_setup_refused_half_way_is_cleaned(device: FakeDevice) -> None:
    """A first setup that the device stops leaves nothing behind, and the push as it was."""
    device.fail["create_rule"] = EcoDevices3ResponseError("x")
    device.fail_after["create_rule"] = 3
    with pytest.raises(PushSetupError) as raised:
        await apply(device, {"relays": ["1", "2"]})

    assert (raised.value.reason, raised.value.left) == ("refused", Created())
    assert set(device.scenes) == {USER_SCENE}
    assert set(device.rules) == {USER_RULE}
    assert device.log[-1] == ("set_push", PUSH, "192.0.2.99", 8080, "/old?x=1")


async def test_first_setup_that_cannot_be_cleaned_is_remembered(device: FakeDevice) -> None:
    """When the cleaning is refused as well, what stays on the device is remembered."""
    device.fail["create_rule"] = EcoDevices3ResponseError("x")
    device.fail["delete_scene"] = EcoDevices3ResponseError("x")
    with pytest.raises(PushSetupError) as raised:
        await apply(device, {"relays": ["1"]})

    left = raised.value.left
    # The push is still the one of Home Assistant: its old settings stay in memory.
    assert (raised.value.reason, left.rule_ids, left.before) == ("refused", (), BEFORE)
    assert set(left.scene_ids) == set(device.scenes) - {USER_SCENE}


async def test_change_refused_half_way_is_left_to_finish(device: FakeDevice) -> None:
    """A setup that already worked is not undone by a change that fails."""
    created = await apply(device, {"relays": ["1"]})
    device.fail["create_rule"] = EcoDevices3ResponseError("x")
    with pytest.raises(PushSetupError) as raised:
        await apply(device, {"relays": ["1", "2"]}, created)

    assert (raised.value.reason, raised.value.left) == ("refused", created)
    assert set(created.rule_ids) <= set(device.rules)


async def test_interrupted_setup_is_finished_later(device: FakeDevice) -> None:
    """Rules left out of the scene by a device that stopped answering are placed later."""
    device.fail["set_scene_rules"] = EcoDevices3ConnectionError("x")
    with pytest.raises(PushSetupError) as raised:
        await apply(device, {"relays": ["1"]})
    assert raised.value.reason == "cannot_connect"
    left = raised.value.left
    assert (len(left.rule_ids), len(left.scene_ids)) == (2, 1)

    device.fail.clear()
    device.log.clear()
    created = await apply(device, {"relays": ["1"]}, left)

    assert device.calls() == ["set_push", "set_scene_rules"]
    assert created.rule_ids == left.rule_ids
    assert device.scenes[created.scene_ids[0]].rule_ids == left.rule_ids


async def test_request_not_kept_by_the_device(device: FakeDevice) -> None:
    """A request the device cut short is put back: it would call a wrong address."""
    device.truncate = True
    with pytest.raises(PushSetupError) as raised:
        await apply(device, {"relays": ["1"]})

    assert (raised.value.reason, raised.value.left) == ("refused", Created())
    assert device.calls() == ["create_scene", "set_push", "set_push", "delete_scene"]
    assert device.log[2] == ("set_push", PUSH, "192.0.2.99", 8080, "/old?x=1")
    assert len(device.rules) == 1


async def test_same_push_keeps_its_first_memory(device: FakeDevice) -> None:
    """Choosing again does not take the settings of Home Assistant for the old ones."""
    first = await apply(device, {"relays": ["1"]})
    second = await apply(device, {"relays": ["2"]}, first)

    assert second.before == BEFORE


async def test_other_push_puts_the_first_one_back(device: FakeDevice) -> None:
    """Changing push gives the first one its settings back and remembers the new one."""
    first = await apply(device, {"relays": ["1"]})
    second = await apply(device, {"relays": ["1"]}, first, push_id=OTHER_PUSH)

    assert device.uris[PUSH] == "/old?x=1"
    assert second.before == PushBefore(OTHER_PUSH, "", 80, "")
    assert device.uris[OTHER_PUSH].startswith(WEBHOOK)
    # The rules sent the first push: they are replaced by rules that send the other one.
    assert all(device.rules[rule_id].outputs == (1, 150995200) for rule_id in second.rule_ids)
    assert set(device.rules) == {USER_RULE, *second.rule_ids}


async def test_earlier_setup_without_memory(device: FakeDevice) -> None:
    """A push changed before anything was remembered is not taken as its old self."""
    first = await apply(device, {"relays": ["1"]})
    forgotten = Created(first.scene_ids, first.rule_ids)
    second = await apply(device, {"relays": ["2"]}, forgotten)

    assert second.before is None


async def test_vanished_push_is_not_put_back(device: FakeDevice) -> None:
    """A push deleted by the user is not written to when removing."""
    created = await apply(device, {"relays": ["1"]})
    device.pushes = []
    device.log.clear()

    left = await remove(device, created)

    assert "set_push" not in device.calls()
    assert left == Created()


async def test_remove_without_memory_of_the_push(device: FakeDevice) -> None:
    """A push whose first settings are not known is left as it is."""
    created = await apply(device, {"relays": ["1"]})
    device.log.clear()

    left = await remove(device, Created(created.scene_ids, created.rule_ids))

    assert "set_push" not in device.calls()
    assert left == Created()

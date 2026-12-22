"""Set the device so that it calls Home Assistant when a relay or an input changes.

The device cannot call on a change: it can only act when a state is reached.
Each relay or input followed therefore gets two rules, one for each state, and
both send the same push. The push carries the state of everything it follows.

A push has one scene, and a scene of the device holds twelve rules: a push
therefore follows six relays or inputs at most. More of them need another push.

Only what was created here is ever removed: the identifiers are remembered, and
each one is checked against what the device holds before it is deleted. The push
is remembered as it was before its first change, and put back when removing.

The device is fragile when written to. Changes are therefore sent one at a
time, with a pause, and only the ones that are needed: a rule is taken out of
its scene before it is deleted, so that a scene never names a rule that is
gone. The scenes and rules of the user are noted before the first change and
looked at again after each one: at the first difference everything stops.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from . import scenario
from .api import (
    EcoDevices3Client,
    EcoDevices3ConnectionError,
    EcoDevices3Error,
)
from .const import (
    CONF_CREATED_RULES,
    CONF_CREATED_SCENES,
    CONF_METER_PULSES,
    CONF_PULSES,
    CONF_PUSH_BEFORE,
    CONF_PUSHES,
    CONF_RELAYS,
    CONF_X8R_RELAYS,
)
from .models import Push, Rule, Scene

SCENE_NAME: Final = "Home Assistant"
RULE_PREFIX: Final = "HA "
# Each relay or input needs two rules: one when it turns on, one when it turns off.
RULES_PER_ELEMENT: Final = 2
# A push has one scene: this is how many relays and inputs it can follow.
MAX_ELEMENTS: Final = scenario.RULES_PER_SCENE // RULES_PER_ELEMENT
# Longest name of a scene, in bytes, kept well under what the device stores.
_SCENE_NAME_BYTES: Final = 40
_STATE_NAMES: Final = (("on", ()), ("off", (scenario.OPERATOR_NOT,)))

type Snapshot = dict[str, list[list[Any]]]
"""Scenes and rules of the user, as lists that can be kept in the options of an entry."""
_INDEX_MASK: Final = 0xFFFF

# Port given back to a push that had none.
DEFAULT_PUSH_PORT: Final = 80

# How the device writes a state in the call of a push.
_STATES: Final = {"ON": True, "OFF": False}

# Name of the list of states in the call of the push, and of the push that calls.
STATES_KEY: Final = "s"
PUSH_KEY: Final = "push"
# Longest request the device keeps for a push; one character more is refused (firmware 1.4.0).
MAX_REQUEST: Final = 255

# Seconds left to the device after each change, before it is read again.
WRITE_PAUSE = 1.0

REASON_OTHERS_CHANGED: Final = "others_changed"
REASON_PUSH_GONE: Final = "push_gone"
REASON_REFUSED: Final = "refused"
REASON_TOO_LONG: Final = "too_long"
REASON_TOO_MANY: Final = "too_many"
REASON_CANNOT_CONNECT: Final = "cannot_connect"


@dataclass(frozen=True, slots=True)
class Element:
    """One relay or input the device tells about."""

    key: str
    """Name of its value in the call of the push."""
    source: int
    """Identifier of its state in the scenario engine."""


@dataclass(frozen=True, slots=True)
class PushBefore:
    """A push as it was before the integration changed it."""

    push_id: int
    address: str
    port: int
    uri: str


@dataclass(frozen=True, slots=True)
class Created:
    """What the integration changed on the device: scenes, rules and the push."""

    scene_ids: tuple[int, ...] = ()
    rule_ids: tuple[int, ...] = ()
    before: PushBefore | None = None
    """The push as it was, ``None`` when it is not known or already put back."""

    def __bool__(self) -> bool:
        """Tell whether anything is left to remove or to put back."""
        return bool(self.scene_ids or self.rule_ids or self.before)

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> Created:
        """Return what the options of an entry remember."""
        before = options.get(CONF_PUSH_BEFORE)
        return cls(
            scene_ids=tuple(options.get(CONF_CREATED_SCENES, ())),
            rule_ids=tuple(options.get(CONF_CREATED_RULES, ())),
            before=PushBefore(**before) if before else None,
        )

    def as_options(self) -> dict[str, Any]:
        """Return the options that remember this."""
        options: dict[str, Any] = {
            CONF_CREATED_SCENES: list(self.scene_ids),
            CONF_CREATED_RULES: list(self.rule_ids),
        }
        if self.before:
            options[CONF_PUSH_BEFORE] = {
                "push_id": self.before.push_id,
                "address": self.before.address,
                "port": self.before.port,
                "uri": self.before.uri,
            }
        return options


class PushSetupError(Exception):
    """The device could not be set, or not completely."""

    def __init__(self, reason: str, left: Created | None = None) -> None:
        """Keep why it failed and what could not be removed afterwards."""
        super().__init__(reason)
        self.reason = reason
        self.left = left or Created()


def relay_key(number: int | str) -> str:
    """Return the name of a relay of the device in the call of the push."""
    return f"r{number}"


def pulse_key(number: int | str) -> str:
    """Return the name of a pulse input in the call of the push."""
    return f"p{number}"


def x8r_key(index: int, number: int | str) -> str:
    """Return the name of a relay of an X-8R in the call of the push."""
    return f"x{index}r{number}"


def pushed_states(
    query: Mapping[str, str], followed: Mapping[str, Sequence[str]] | None = None
) -> dict[str, bool]:
    """Return the states a call of a push carries; anything else is left out.

    A push set here says which one it is and gives its states in one list, in
    the order of what it follows. A push made by hand may name each state instead.
    """
    named = dict(query)
    keys = (followed or {}).get(named.pop(PUSH_KEY, ""), ())
    listed = named.pop(STATES_KEY, "").split(",")
    if len(listed) == len(keys):
        # A list of another length is from another choice of lines: it says nothing sure.
        named.update(zip(keys, listed, strict=True))
    return {key: _STATES[value.upper()] for key, value in named.items() if value.upper() in _STATES}


def scene_name(push_name: str | None, push_id: int) -> str:
    """Return the name of the scene of a push: it tells which push it sends."""
    name = f"{SCENE_NAME} - {push_name or push_id}"
    return name.encode()[:_SCENE_NAME_BYTES].decode(errors="ignore").rstrip(" -")


def groups_of(options: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Return what each push follows and what was created for it, by push."""
    return {key: dict(group) for key, group in options.get(CONF_PUSHES, {}).items()}


def all_created(options: Mapping[str, Any]) -> Created:
    """Return every scene and rule the integration created, for all the pushes."""
    groups = [Created.from_options(group) for group in groups_of(options).values()]
    return Created(
        tuple(scene for group in groups for scene in group.scene_ids),
        tuple(rule for group in groups for rule in group.rule_ids),
    )


def followed_keys(options: Mapping[str, Any], ed3_object_id: int | None) -> dict[str, list[str]]:
    """Return, for each push, the names of what it follows, in the order of its states."""
    return {
        key: [element.key for element in elements_of(group, ed3_object_id)]
        for key, group in groups_of(options).items()
    }


def elements_of(options: Mapping[str, Any], ed3_object_id: int | None) -> tuple[Element, ...]:
    """Return the relays and inputs chosen in the options of an entry."""
    found: list[Element] = []
    if ed3_object_id is not None:
        found += [
            Element(relay_key(number), scenario.ed3_relay_state(ed3_object_id, int(number)))
            for number in options.get(CONF_RELAYS, ())
        ]
        found += [
            Element(pulse_key(number), scenario.ed3_pulse_state(ed3_object_id, int(number)))
            for field in (CONF_PULSES, CONF_METER_PULSES)
            for number in options.get(field, ())
        ]
    for value in options.get(CONF_X8R_RELAYS, ()):
        object_id, _, number = value.partition(":")
        found.append(
            Element(
                x8r_key(int(object_id) & _INDEX_MASK, number),
                scenario.x8r_relay_state(int(object_id), int(number)),
            )
        )
    return tuple(found)


def push_uri(webhook_path: str, push_id: int, elements: Sequence[Element]) -> str:
    """Return what the push calls: the webhook, its own identifier and its states.

    The states are given in one list, without their names: the device refuses a
    request longer than ``MAX_REQUEST``.
    """
    states = ",".join(scenario.variable(element.source) for element in elements)
    if not states:
        return webhook_path
    return f"{webhook_path}?{PUSH_KEY}={push_id}&{STATES_KEY}={states}"


def max_elements(webhook_path: str, push_id: int, elements: Sequence[Element]) -> int:
    """Return how many of the elements, taken in order, one push can follow."""
    return next(
        (
            count
            for count in range(min(len(elements), MAX_ELEMENTS), 0, -1)
            if len(push_uri(webhook_path, push_id, elements[:count])) <= MAX_REQUEST
        ),
        0,
    )


def _scene_line(scene: Scene) -> list[Any]:
    return [scene.object_id, scene.name, list(scene.rule_ids), scene.is_enabled]


def _rule_line(rule: Rule) -> list[Any]:
    return [rule.object_id, rule.name, list(rule.inputs), list(rule.outputs), rule.is_enabled]


def _reason(err: EcoDevices3Error) -> str:
    """Tell a device that cannot be reached from one that refuses."""
    return REASON_CANNOT_CONNECT if isinstance(err, EcoDevices3ConnectionError) else REASON_REFUSED


async def async_snapshot(client: EcoDevices3Client, created: Created) -> Snapshot:
    """Note the scenes and rules that are not the ones of the integration."""
    try:
        scenes = await client.async_get_scenes()
        rules = await client.async_get_rules()
    except EcoDevices3Error as err:
        raise PushSetupError(_reason(err), created) from err
    return {
        "scenes": [_scene_line(s) for s in scenes if s.object_id not in created.scene_ids],
        "rules": [_rule_line(r) for r in rules if r.object_id not in created.rule_ids],
    }


async def async_missing(client: EcoDevices3Client, snapshot: Snapshot) -> tuple[int, int]:
    """Count the noted scenes and rules the device no longer holds."""
    try:
        scenes = {scene.object_id for scene in await client.async_get_scenes()}
        rules = {rule.object_id for rule in await client.async_get_rules()}
    except EcoDevices3Error as err:
        raise PushSetupError(_reason(err)) from err
    return (
        sum(1 for line in snapshot.get("scenes", ()) if line[0] not in scenes),
        sum(1 for line in snapshot.get("rules", ()) if line[0] not in rules),
    )


async def async_restore(client: EcoDevices3Client, snapshot: Snapshot) -> None:
    """Create again the noted scenes and rules the device lost.

    A rule created again gets a new identifier: the scenes created again name it.
    """
    try:
        scenes = {scene.object_id for scene in await client.async_get_scenes()}
        rules = {rule.object_id for rule in await client.async_get_rules()}
        renamed: dict[int, int] = {}
        for rule_id, name, inputs, outputs, _enabled in snapshot.get("rules", ()):
            if rule_id not in rules:
                renamed[rule_id] = await client.async_create_rule(name or "", inputs, outputs)
                await asyncio.sleep(WRITE_PAUSE)
        known = rules | set(renamed)
        for scene_id, name, rule_ids, _enabled in snapshot.get("scenes", ()):
            if scene_id not in scenes:
                new_id = await client.async_create_scene(name or "")
                await asyncio.sleep(WRITE_PAUSE)
                await client.async_set_scene_rules(
                    new_id, [renamed.get(rule, rule) for rule in rule_ids if rule in known]
                )
                await asyncio.sleep(WRITE_PAUSE)
    except EcoDevices3Error as err:
        raise PushSetupError(_reason(err)) from err


class _Work:
    """Send one change at a time, and watch that nothing of the user moves."""

    def __init__(
        self,
        client: EcoDevices3Client,
        previous: Created,
        snapshot: Snapshot,
        scene: str = SCENE_NAME,
    ) -> None:
        self.client = client
        self._scene = scene
        self.scene_ids = list(previous.scene_ids)
        self.rule_ids = list(previous.rule_ids)
        self.before = previous.before
        self._snapshot = snapshot
        self.scenes: dict[int, Scene] = {}
        self.rules: dict[int, Rule] = {}

    def created(self) -> Created:
        """Return what the integration holds on the device right now."""
        return Created(tuple(self.scene_ids), tuple(self.rule_ids), self.before)

    async def check(self) -> None:
        """Read the device again; stop if a scene or a rule of the user changed."""
        self.scenes = {scene.object_id: scene for scene in await self.client.async_get_scenes()}
        self.rules = {rule.object_id: rule for rule in await self.client.async_get_rules()}
        for line in self._snapshot.get("scenes", ()):
            scene = self.scenes.get(line[0])
            if scene is None or _scene_line(scene) != line:
                raise PushSetupError(REASON_OTHERS_CHANGED)
        for line in self._snapshot.get("rules", ()):
            rule = self.rules.get(line[0])
            if rule is None or _rule_line(rule) != line:
                raise PushSetupError(REASON_OTHERS_CHANGED)

    async def settle(self) -> None:
        """Leave the device a moment after a change, then look at it again."""
        await asyncio.sleep(WRITE_PAUSE)
        await self.check()

    async def write(self, change: Awaitable[None]) -> None:
        """Send one change, then let the device settle."""
        await change
        await self.settle()

    async def create(self, change: Awaitable[int], ids: list[int]) -> int:
        """Create a scene or a rule, remember it at once, then let the device settle."""
        new_id = await change
        ids.append(new_id)
        await self.settle()
        return new_id

    async def delete(self, change: Awaitable[None], ids: list[int], old_id: int) -> None:
        """Delete a scene or a rule, forget it at once, then let the device settle."""
        await change
        ids.remove(old_id)
        await self.settle()

    def forget_what_is_gone(self) -> None:
        """Keep only what is still on the device and still looks like what was created."""
        self.rule_ids = [
            rule_id
            for rule_id in self.rule_ids
            if rule_id in self.rules and (self.rules[rule_id].name or "").startswith(RULE_PREFIX)
        ]
        self.scene_ids = [
            scene_id
            for scene_id in self.scene_ids
            if scene_id in self.scenes and (self.scenes[scene_id].name or "").startswith(SCENE_NAME)
        ]

    async def drop(self, rule_ids: Sequence[int]) -> None:
        """Delete rules: out of their scene first, then the scenes left empty."""
        # A rule named by a scene that is not one of the integration is no longer
        # ours to delete: it is left where it is, and forgotten.
        elsewhere = {
            rule
            for scene_id, scene in self.scenes.items()
            if scene_id not in self.scene_ids
            for rule in scene.rule_ids
        }
        self.rule_ids = [rule for rule in self.rule_ids if rule not in elsewhere]
        rule_ids = [rule for rule in rule_ids if rule not in elsewhere]
        gone = set(rule_ids)
        for scene_id in self.scene_ids:
            held = self.scenes[scene_id].rule_ids
            if gone.intersection(held):
                await self.write(
                    self.client.async_set_scene_rules(
                        scene_id, [rule for rule in held if rule not in gone]
                    )
                )
        for rule_id in rule_ids:
            await self.delete(self.client.async_delete_rule(rule_id), self.rule_ids, rule_id)
        for scene_id in list(self.scene_ids):
            if not self.scenes[scene_id].rule_ids:
                await self.delete(
                    self.client.async_delete_scene(scene_id), self.scene_ids, scene_id
                )

    async def put_back(self) -> None:
        """Give the push the address and the request it had, if it still exists."""
        before = self.before
        if before is None:
            return
        if before.push_id in {push.object_id for push in await self.client.async_get_pushes()}:
            await self.write(
                self.client.async_set_push(
                    before.push_id, address=before.address, port=before.port, uri=before.uri
                )
            )
        self.before = None

    async def place(self, rule_ids: Sequence[int]) -> None:
        """Put rules in a scene of the integration that has room, or in a new one."""
        placed = {rule for scene_id in self.scene_ids for rule in self.scenes[scene_id].rule_ids}
        missing = [rule_id for rule_id in rule_ids if rule_id not in placed]
        if not missing:
            return
        scene_id = next(
            (
                scene_id
                for scene_id in self.scene_ids
                if len(self.scenes[scene_id].rule_ids) + len(missing) <= scenario.RULES_PER_SCENE
            ),
            None,
        )
        if scene_id is None:
            scene_id = await self.create(
                self.client.async_create_scene(self._scene), self.scene_ids
            )
        await self.write(
            self.client.async_set_scene_rules(scene_id, [*self.scenes[scene_id].rule_ids, *missing])
        )


async def _async_run(work: _Work, steps: Callable[[], Awaitable[None]]) -> Created:
    """Run changes; a failure reports what the integration holds at that moment."""
    try:
        await work.check()
        work.forget_what_is_gone()
        await steps()
    except EcoDevices3Error as err:
        raise PushSetupError(_reason(err), work.created()) from err
    except PushSetupError as err:
        raise PushSetupError(err.reason, work.created()) from err
    return work.created()


async def async_remove(client: EcoDevices3Client, created: Created, snapshot: Snapshot) -> Created:
    """Remove the scenes and rules created on the device, and put the push back."""
    work = _Work(client, created, snapshot)

    async def steps() -> None:
        await work.drop(list(work.rule_ids))
        await work.put_back()

    return await _async_run(work, steps)


async def _async_set_push(  # noqa: PLR0913 - one value per setting of the push
    work: _Work, push: Push, previous: Created, *, address: str, port: int, uri: str
) -> None:
    """Remember the push as it was, set it, and check that the device kept the request."""
    fresh = not previous.rule_ids and not previous.scene_ids
    moved = previous.before is not None and previous.before.push_id != push.object_id
    if moved:
        await work.put_back()
    noted = work.before is None and (fresh or moved)
    if noted:
        # A push already set by an earlier setup cannot be read as it was.
        work.before = PushBefore(
            push_id=push.object_id,
            address=push.address or "",
            port=push.port or DEFAULT_PUSH_PORT,
            uri=await work.client.async_get_push_request(push.object_id) or "",
        )
    try:
        await work.client.async_set_push(push.object_id, address=address, port=port, uri=uri)
    except EcoDevices3ConnectionError:
        raise
    except EcoDevices3Error:
        if noted:
            # Refused: the push is as it was, there is nothing to put back.
            work.before = None
        raise
    await work.settle()
    if await work.client.async_get_push_request(push.object_id) != uri:
        # The device did not keep the request: it would call a wrong address.
        await work.put_back()
        raise PushSetupError(REASON_REFUSED)


async def async_apply(  # noqa: PLR0913 - one value per setting of the push
    client: EcoDevices3Client,
    *,
    push_id: int,
    address: str,
    port: int,
    webhook_path: str,
    elements: Sequence[Element],
    previous: Created,
    snapshot: Snapshot,
    scene: str = SCENE_NAME,
) -> Created:
    """Set the push, and bring its scene and rules to what the elements need.

    Rules that are already right are kept. At the first failure everything
    stops as it is, and the error says what the integration holds on the device.
    """
    work = _Work(client, previous, snapshot, scene)
    target = scenario.push_send(push_id)
    uri = push_uri(webhook_path, push_id, elements)
    # Both are known before anything is written.
    if len(elements) > MAX_ELEMENTS:
        raise PushSetupError(REASON_TOO_MANY, previous)
    if len(uri) > MAX_REQUEST:
        raise PushSetupError(REASON_TOO_LONG, previous)
    wanted = {
        f"{RULE_PREFIX}{element.key} {state}": (
            (*operators, element.source),
            (scenario.ACTION_SET_ON, target),
        )
        for element in elements
        for state, operators in _STATE_NAMES
    }

    async def steps() -> None:
        pushes = await client.async_get_pushes()
        push = next((push for push in pushes if push.object_id == push_id), None)
        if push is None:
            raise PushSetupError(REASON_PUSH_GONE)
        kept: dict[str, int] = {}
        for rule_id in work.rule_ids:
            rule = work.rules[rule_id]
            name = rule.name or ""
            if name not in kept and wanted.get(name) == (rule.inputs, rule.outputs):
                kept[name] = rule_id
        await work.drop([rule_id for rule_id in work.rule_ids if rule_id not in kept.values()])

        await _async_set_push(work, push, previous, address=address, port=port, uri=uri)

        for element in elements:
            pair: list[int] = []
            for state, _ in _STATE_NAMES:
                name = f"{RULE_PREFIX}{element.key} {state}"
                if name not in kept:
                    kept[name] = await work.create(
                        client.async_create_rule(name, *wanted[name]), work.rule_ids
                    )
                pair.append(kept[name])
            await work.place(pair)

    return await _async_run(work, steps)

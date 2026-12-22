"""Set the device so that it calls Home Assistant when a relay or an input changes.

The device cannot call on a change: it can only act when a state is reached.
Each relay or input followed therefore gets two rules, one for each state, and
both send the same push. The push carries the state of everything it follows.

A push has one scene, and a scene of the device holds twelve rules: a push
therefore follows six relays or inputs at most. More of them need another push.

Nothing is remembered in Home Assistant: what is set is read on the device each
time, so that a change made in the web interface of the device is seen as it is.
A rule belongs to a push when its name starts with ``HA `` and all it does is
send that push; a scene belongs to it when it only holds such rules. Nothing
else is ever changed or removed.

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
import logging
from typing import Any, Final

from . import scenario
from .api import (
    EcoDevices3Client,
    EcoDevices3ConnectionError,
    EcoDevices3Error,
)
from .const import (
    CONF_METER_PULSES,
    CONF_PULSES,
    CONF_RELAYS,
    CONF_X8R_RELAYS,
)
from .models import Push, Rule, Scene

_LOGGER = logging.getLogger(__name__)

SCENE_NAME: Final = "HA"
RULE_PREFIX: Final = "HA "
# Each relay or input needs two rules: one when it turns on, one when it turns off.
RULES_PER_ELEMENT: Final = 2
# Why six sensors at most per push (a constraint of the GCE scenario engine):
# - a scenario (scene) of the device only accepts 12 rules;
# - the engine cannot act on "changed", only on "is on" or "is off", so each
#   relay or input followed needs 2 rules;
# - a push keeps to one scene, so that what is written stays readable on the device.
# 12 rules / 2 rules per sensor = 6 sensors. More of them need one more push.
MAX_ELEMENTS: Final = scenario.RULES_PER_SCENE // RULES_PER_ELEMENT
# Longest name given to a scene, in bytes. The device (firmware 1.4.0) refused
# to create a scene with a 32 character name, and holds one of 27 bytes: names
# are kept short, and made of letters, figures and spaces only.
_SCENE_NAME_BYTES: Final = 24
_STATE_NAMES: Final = (("on", ()), ("off", (scenario.OPERATOR_NOT,)))

type Snapshot = dict[str, list[list[Any]]]
"""Scenes and rules of the user, noted for the time of one setup."""
_INDEX_MASK: Final = 0xFFFF

# Port given back to a push that had none.
DEFAULT_PUSH_PORT: Final = 80

# How the device writes a state in the call of a push.
_STATES: Final = {"ON": True, "OFF": False}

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

ELEMENT_FIELDS: Final = (CONF_RELAYS, CONF_X8R_RELAYS, CONF_PULSES, CONF_METER_PULSES)


@dataclass(frozen=True, slots=True)
class Element:
    """One relay or input the device tells about."""

    key: str
    """Name of its value in the call of the push."""
    source: int
    """Identifier of its state in the scenario engine."""


@dataclass(frozen=True, slots=True)
class PushBefore:
    """A push as it was before a setup changed it, kept for the time of that setup."""

    push_id: int
    address: str
    port: int
    uri: str


@dataclass(frozen=True, slots=True)
class Created:
    """What the integration holds on the device for one push: its scene and its rules."""

    scene_ids: tuple[int, ...] = ()
    rule_ids: tuple[int, ...] = ()
    before: PushBefore | None = None
    """The push as it was when a setup started, to put it back if that setup fails."""

    def __bool__(self) -> bool:
        """Tell whether anything is left to remove or to put back."""
        return bool(self.scene_ids or self.rule_ids or self.before)


class PushSetupError(Exception):
    """The device could not be set, or not completely."""

    def __init__(self, reason: str, left: Created | None = None) -> None:
        """Keep why it failed and what is left on the device afterwards."""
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


def pushed_states(query: Mapping[str, str]) -> dict[str, bool]:
    """Return the states a call of a push carries; anything else is left out.

    Each state comes with its name, so nothing has to be remembered to read it.
    """
    return {key: _STATES[value.upper()] for key, value in query.items() if value.upper() in _STATES}


def scene_name(push_name: str | None, push_id: int) -> str:
    """Return the name of the scene of a push: it tells which push it sends."""
    name = f"{SCENE_NAME} {push_name or push_id}"
    return name.encode()[:_SCENE_NAME_BYTES].decode(errors="ignore").rstrip()


def created_for(
    scenes: Sequence[Scene], rules: Sequence[Rule], push_id: int, push_name: str | None
) -> Created:
    """Find, in what was read on the device, the scene and the rules of a push.

    A rule is one of them when its name starts with ``HA `` and all it does is
    send that push. A scene is one of them when it holds such rules and nothing
    else, or when it is empty and bears the name given to the scene of that push.
    """
    sends = (scenario.ACTION_SET_ON, scenario.push_send(push_id))
    rule_ids = tuple(
        rule.object_id
        for rule in rules
        if (rule.name or "").startswith(RULE_PREFIX) and rule.outputs == sends
    )
    name = scene_name(push_name, push_id)
    scene_ids = tuple(
        scene.object_id
        for scene in scenes
        if (set(scene.rule_ids) <= set(rule_ids) if scene.rule_ids else scene.name == name)
    )
    return Created(scene_ids, rule_ids)


def sources_of(
    candidates: Mapping[str, Sequence[str]], ed3_object_id: int | None
) -> dict[int, tuple[str, str]]:
    """Return, for the source of each relay or input that can be followed, its field and value."""
    return {
        element.source: (field, value)
        for field in ELEMENT_FIELDS
        for value in candidates.get(field, ())
        for element in elements_of({field: [value]}, ed3_object_id)
    }


def followed_on_device(
    scenes: Sequence[Scene],
    rules: Sequence[Rule],
    created: Created,
    sources: Mapping[int, tuple[str, str]],
) -> tuple[dict[str, list[str]], bool]:
    """Read what a push follows from its rules on the device.

    Returns the lines that have a rule, by field, and whether what was found is
    sound: one scene, that holds every rule, and two rules for each line. When
    it is not, nothing is repaired: the push is to be removed and set again.
    """
    in_scene = {
        rule for scene in scenes if scene.object_id in created.scene_ids for rule in scene.rule_ids
    }
    seen: dict[tuple[str, str], set[tuple[int, ...]]] = {}
    known = 0
    for rule in rules:
        if rule.object_id in created.rule_ids and rule.inputs and rule.inputs[-1] in sources:
            known += 1
            seen.setdefault(sources[rule.inputs[-1]], set()).add(tuple(rule.inputs[:-1]))
    choice: dict[str, list[str]] = {field: [] for field in ELEMENT_FIELDS}
    for field, value in seen:
        choice[field].append(value)
    both = {operators for _, operators in _STATE_NAMES}
    sound = (
        len(created.scene_ids) == 1
        and set(created.rule_ids) == in_scene
        and known == len(created.rule_ids) == RULES_PER_ELEMENT * len(seen)
        and all(states == both for states in seen.values())
    )
    return choice, sound


def elements_of(options: Mapping[str, Any], ed3_object_id: int | None) -> tuple[Element, ...]:
    """Return the relays and inputs ticked, with the name and the source of each."""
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


def push_uri(webhook_path: str, elements: Sequence[Element]) -> str:
    """Return what the push calls: the webhook, with the state of each element by name.

    With its name, a state can be read without remembering what the push follows.
    """
    states = "&".join(f"{element.key}={scenario.variable(element.source)}" for element in elements)
    return f"{webhook_path}?{states}" if states else webhook_path


def max_elements(webhook_path: str, elements: Sequence[Element]) -> int:
    """Return how many of the elements, taken in order, one push can follow."""
    return next(
        (
            count
            for count in range(min(len(elements), MAX_ELEMENTS), 0, -1)
            if len(push_uri(webhook_path, elements[:count])) <= MAX_REQUEST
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


class _Work:
    """Send one change at a time, and watch that nothing of the user moves."""

    def __init__(
        self,
        client: EcoDevices3Client,
        previous: Created,
        snapshot: Snapshot,
    ) -> None:
        self.client = client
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
                _LOGGER.debug("Scene %s of the user changed or left the device", line[0])
                raise PushSetupError(REASON_OTHERS_CHANGED)
        for line in self._snapshot.get("rules", ()):
            rule = self.rules.get(line[0])
            if rule is None or _rule_line(rule) != line:
                _LOGGER.debug("Rule %s of the user changed or left the device", line[0])
                raise PushSetupError(REASON_OTHERS_CHANGED)

    async def settle(self) -> None:
        """Leave the device a moment after a change, then look at it again."""
        await asyncio.sleep(WRITE_PAUSE)
        await self.check()
        _LOGGER.debug(
            "After the change: %s scenes and %s rules on the device, %s and %s of them set here",
            len(self.scenes),
            len(self.rules),
            len(self.scene_ids),
            len(self.rule_ids),
        )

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

    def right(self, wanted: Mapping[str, tuple[Any, Any]]) -> dict[str, int]:
        """Return the rules of the integration that are already what is wanted, by name."""
        kept: dict[str, int] = {}
        for rule_id in self.rule_ids:
            rule = self.rules[rule_id]
            name = rule.name or ""
            if name not in kept and wanted.get(name) == (rule.inputs, rule.outputs):
                kept[name] = rule_id
        return kept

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

    async def drop(self, rule_ids: Sequence[int], *, scenes: bool = True) -> None:
        """Delete rules: out of their scene first, then the scenes left empty.

        ``scenes`` is false when the scene is about to be filled again.
        """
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
        for scene_id in list(self.scene_ids) if scenes else ():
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
        """Put rules in the scene of the push, which exists before any rule does."""
        scene_id = self.scene_ids[0]
        held = self.scenes[scene_id].rule_ids
        missing = [rule_id for rule_id in rule_ids if rule_id not in held]
        if missing:
            await self.write(self.client.async_set_scene_rules(scene_id, [*held, *missing]))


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


async def _async_undo(
    client: EcoDevices3Client, previous: Created, err: PushSetupError, snapshot: Snapshot
) -> Created:
    """Clean up after a first setup that stopped; return what is left on the device.

    A first setup that stops half-way leaves nothing behind: its scene and rules
    are deleted, and the push is put back as it was. An earlier setup is left to
    the user to finish or to remove, and nothing more is written to a device that
    does not answer, or whose own scenes moved.
    """
    if previous or err.reason in (REASON_CANNOT_CONNECT, REASON_OTHERS_CHANGED):
        return err.left
    try:
        return await async_remove(client, err.left, snapshot)
    except PushSetupError as again:
        return again.left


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
    work = _Work(client, previous, snapshot)
    target = scenario.push_send(push_id)
    uri = push_uri(webhook_path, elements)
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
        kept = work.right(wanted)
        await work.drop(
            [rule_id for rule_id in work.rule_ids if rule_id not in kept.values()], scenes=False
        )

        # The scene comes first: when the device refuses it, no rule was created
        # and the push was not touched.
        if not work.scene_ids:
            await work.create(client.async_create_scene(scene), work.scene_ids)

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

    try:
        return await _async_run(work, steps)
    except PushSetupError as err:
        raise PushSetupError(
            err.reason, await _async_undo(client, previous, err, snapshot)
        ) from err.__cause__

"""Set the device so that it calls Home Assistant when a relay or an input changes.

The device cannot call on a change: it can only act when a state is reached.
Each relay or input followed therefore gets two rules, one for each state, and
both send the same push. The push carries the state of everything followed, so
one call says it all.

Only what was created here is ever removed: the identifiers are remembered, and
each one is checked against what the device holds before it is deleted. The push
is remembered as it was before its first change, and put back when removing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import batched
from typing import Any, Final

from . import scenario
from .api import (
    EcoDevices3Client,
    EcoDevices3ConnectionError,
    EcoDevices3Error,
    EcoDevices3ResponseError,
)
from .const import (
    CONF_CREATED_RULES,
    CONF_CREATED_SCENES,
    CONF_METER_PULSES,
    CONF_PULSES,
    CONF_PUSH_BEFORE,
    CONF_RELAYS,
    CONF_X8R_RELAYS,
)
from .models import Push

SCENE_NAME: Final = "Home Assistant"
RULE_PREFIX: Final = "HA "
# Each relay or input needs two rules: one when it turns on, one when it turns off.
RULES_PER_ELEMENT: Final = 2
_ELEMENTS_PER_SCENE: Final = scenario.RULES_PER_SCENE // RULES_PER_ELEMENT
_INDEX_MASK: Final = 0xFFFF

# Port given back to a push that had none.
DEFAULT_PUSH_PORT: Final = 80

REASON_PUSH_GONE: Final = "push_gone"
REASON_REFUSED: Final = "refused"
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


def scene_count(elements: int) -> int:
    """Return how many scenes a number of relays and inputs needs."""
    return -(-elements // _ELEMENTS_PER_SCENE)


def elements_of(options: Mapping[str, Any], ed3_object_id: int | None) -> tuple[Element, ...]:
    """Return the relays and inputs chosen in the options of an entry."""
    found: list[Element] = []
    if ed3_object_id is not None:
        found += [
            Element(f"r{number}", scenario.ed3_relay_state(ed3_object_id, int(number)))
            for number in options.get(CONF_RELAYS, ())
        ]
        found += [
            Element(f"p{number}", scenario.ed3_pulse_state(ed3_object_id, int(number)))
            for field in (CONF_PULSES, CONF_METER_PULSES)
            for number in options.get(field, ())
        ]
    for value in options.get(CONF_X8R_RELAYS, ()):
        object_id, _, number = value.partition(":")
        found.append(
            Element(
                f"x{int(object_id) & _INDEX_MASK}r{number}",
                scenario.x8r_relay_state(int(object_id), int(number)),
            )
        )
    return tuple(found)


def push_uri(webhook_path: str, elements: Sequence[Element]) -> str:
    """Return what the push calls: the webhook, with the state of every element."""
    query = "&".join(f"{element.key}={scenario.variable(element.source)}" for element in elements)
    return f"{webhook_path}?{query}" if query else webhook_path


async def _async_delete(client: EcoDevices3Client, created: Created) -> None:
    """Delete what is still on the device and still looks like what was created."""
    if not created.scene_ids and not created.rule_ids:
        return
    ours = set(created.rule_ids)
    scenes = {scene.object_id: scene for scene in await client.async_get_scenes()}
    rules = {rule.object_id: rule for rule in await client.async_get_rules()}
    for rule_id in created.rule_ids:
        rule = rules.get(rule_id)
        if rule is not None and (rule.name or "").startswith(RULE_PREFIX):
            await client.async_delete_rule(rule_id)
    for scene_id in created.scene_ids:
        scene = scenes.get(scene_id)
        # A scene that got a rule from someone else is theirs to keep.
        if (
            scene is not None
            and (scene.name or "").startswith(SCENE_NAME)
            and ours.issuperset(scene.rule_ids)
        ):
            await client.async_delete_scene(scene_id)


def _reason(err: EcoDevices3Error) -> str:
    """Tell a device that cannot be reached from one that refuses."""
    return REASON_CANNOT_CONNECT if isinstance(err, EcoDevices3ConnectionError) else REASON_REFUSED


async def _async_put_back(client: EcoDevices3Client, before: PushBefore | None) -> None:
    """Give a push the address and the request it had, if it still exists."""
    if before is None:
        return
    if before.push_id in {push.object_id for push in await client.async_get_pushes()}:
        await client.async_set_push(
            before.push_id, address=before.address, port=before.port, uri=before.uri
        )


async def async_remove(client: EcoDevices3Client, created: Created) -> None:
    """Remove the scenes and rules created on the device, and put the push back."""
    try:
        await _async_delete(client, created)
        await _async_put_back(client, created.before)
    except EcoDevices3Error as err:
        raise PushSetupError(_reason(err), created) from err


async def _async_before(
    client: EcoDevices3Client, push_id: int, previous: Created, pushes: Sequence[Push]
) -> PushBefore | None:
    """Return the push as it was before the integration, putting another one back.

    A push already changed by an earlier setup that kept no memory of it cannot
    be read as it was: nothing is remembered for it.
    """
    if previous.before and previous.before.push_id == push_id:
        return previous.before
    await _async_put_back(client, previous.before)
    if previous.before is None and (previous.scene_ids or previous.rule_ids):
        return None
    push = next(push for push in pushes if push.object_id == push_id)
    return PushBefore(
        push_id=push_id,
        address=push.address or "",
        port=push.port or DEFAULT_PUSH_PORT,
        uri=await client.async_get_push_request(push_id) or "",
    )


async def _async_create(
    client: EcoDevices3Client,
    elements: Sequence[Element],
    target: int,
    scene_ids: list[int],
    rule_ids: list[int],
) -> None:
    """Create the rules and their scenes; what is created is added to the lists at once."""
    for position, chunk in enumerate(batched(elements, _ELEMENTS_PER_SCENE, strict=False)):
        in_scene: list[int] = []
        for element in chunk:
            for state, operators in (("on", ()), ("off", (scenario.OPERATOR_NOT,))):
                rule_id = await client.async_create_rule(
                    f"{RULE_PREFIX}{element.key} {state}",
                    (*operators, element.source),
                    (scenario.ACTION_SET_ON, target),
                )
                rule_ids.append(rule_id)
                in_scene.append(rule_id)
        scene_id = await client.async_create_scene(
            SCENE_NAME if not position else f"{SCENE_NAME} {position + 1}"
        )
        scene_ids.append(scene_id)
        await client.async_set_scene_rules(scene_id, in_scene)


async def async_apply(  # noqa: PLR0913 - one value per setting of the push
    client: EcoDevices3Client,
    *,
    push_id: int,
    address: str,
    port: int,
    webhook_path: str,
    elements: Sequence[Element],
    previous: Created,
) -> Created:
    """Set the push, then create the scenes and rules that send it.

    What was created before is removed first. When the device refuses a step,
    what this call created is removed again, the push is put back, and the
    error says what is left.
    """
    try:
        pushes = await client.async_get_pushes()
    except EcoDevices3Error as err:
        raise PushSetupError(_reason(err), previous) from err
    if push_id not in {push.object_id for push in pushes}:
        raise PushSetupError(REASON_PUSH_GONE, previous)
    try:
        await _async_delete(client, previous)
        before = await _async_before(client, push_id, previous, pushes)
    except EcoDevices3Error as err:
        raise PushSetupError(_reason(err), previous) from err

    target = scenario.push_send(push_id)
    uri = push_uri(webhook_path, elements)
    scene_ids: list[int] = []
    rule_ids: list[int] = []
    written = False
    try:
        await client.async_set_push(push_id, address=address, port=port, uri=uri)
        written = True
        if await client.async_get_push_request(push_id) != uri:
            # Too long for the device, most likely: it would call a wrong address.
            raise EcoDevices3ResponseError("The device did not keep the request of the push")
        await _async_create(client, elements, target, scene_ids, rule_ids)
    except EcoDevices3Error as err:
        made = Created(tuple(scene_ids), tuple(rule_ids), before)
        try:
            await _async_delete(client, made)
            if written:
                await _async_put_back(client, before)
        except EcoDevices3Error:
            raise PushSetupError(_reason(err), made) from err
        raise PushSetupError(_reason(err)) from err
    return Created(tuple(scene_ids), tuple(rule_ids), before)

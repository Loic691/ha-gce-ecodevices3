"""Set the device so that it calls Home Assistant when a relay or an input changes.

The device cannot call on a change: it can only act when a state is reached.
Each relay or input followed therefore gets two rules, one for each state, and
both send the same push. The push carries the state of everything followed, so
one call says it all.

Only what was created here is ever removed: the identifiers are remembered, and
each one is checked against what the device holds before it is deleted.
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
)
from .const import (
    CONF_CREATED_RULES,
    CONF_CREATED_SCENES,
    CONF_METER_PULSES,
    CONF_PULSES,
    CONF_RELAYS,
    CONF_X8R_RELAYS,
)

SCENE_NAME: Final = "Home Assistant"
RULE_PREFIX: Final = "HA "
# Each relay or input needs two rules: one when it turns on, one when it turns off.
RULES_PER_ELEMENT: Final = 2
_ELEMENTS_PER_SCENE: Final = scenario.RULES_PER_SCENE // RULES_PER_ELEMENT
_INDEX_MASK: Final = 0xFFFF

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
class Created:
    """Scenes and rules created on the device by the integration."""

    scene_ids: tuple[int, ...] = ()
    rule_ids: tuple[int, ...] = ()

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> Created:
        """Return what the options of an entry remember."""
        return cls(
            scene_ids=tuple(options.get(CONF_CREATED_SCENES, ())),
            rule_ids=tuple(options.get(CONF_CREATED_RULES, ())),
        )

    def as_options(self) -> dict[str, list[int]]:
        """Return the options that remember this."""
        return {
            CONF_CREATED_SCENES: list(self.scene_ids),
            CONF_CREATED_RULES: list(self.rule_ids),
        }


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


async def async_remove(client: EcoDevices3Client, created: Created) -> None:
    """Remove the scenes and rules created on the device, and nothing else."""
    try:
        await _async_delete(client, created)
    except EcoDevices3Error as err:
        raise PushSetupError(_reason(err), created) from err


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
    what this call created is removed again and the error says what is left.
    """
    try:
        pushes = await client.async_get_pushes()
    except EcoDevices3Error as err:
        raise PushSetupError(_reason(err), previous) from err
    if push_id not in {push.object_id for push in pushes}:
        raise PushSetupError(REASON_PUSH_GONE, previous)
    await async_remove(client, previous)

    target = scenario.push_send(push_id)
    scene_ids: list[int] = []
    rule_ids: list[int] = []
    try:
        await client.async_set_push(
            push_id, address=address, port=port, uri=push_uri(webhook_path, elements)
        )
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
    except EcoDevices3Error as err:
        made = Created(tuple(scene_ids), tuple(rule_ids))
        try:
            await _async_delete(client, made)
        except EcoDevices3Error:
            raise PushSetupError(_reason(err), made) from err
        raise PushSetupError(_reason(err)) from err
    return Created(tuple(scene_ids), tuple(rule_ids))

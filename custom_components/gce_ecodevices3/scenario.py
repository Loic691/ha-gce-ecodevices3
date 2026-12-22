"""Identifiers used by the scenario engine of the EcoDevices 3.

A rule and a push variable name a value by a source identifier. The API does
not list these identifiers: they are computed from the identifier of the
object, which the API gives, and from the place of the value in that object.

Nothing here is in the API documentation of the manufacturer. Only the places
checked on a device with firmware 1.4.0 are given.
"""

from __future__ import annotations

from typing import Final

_KIND_SHIFT: Final = 16
_SOURCE_SHIFT: Final = 23
_INDEX_MASK: Final = 0xFFFF
_SLOTS_PER_OBJECT: Final = 128

# Place of a value in its object, for the first relay or input.
_ED3_PULSE_STATE: Final = 24
_ED3_RELAY_STATE: Final = 32
_X8R_RELAY_STATE: Final = 16
_PUSH_SEND: Final = 0

# Operators of an event and actions of a result, as stored in a rule.
OPERATOR_NOT: Final = 1
ACTION_SET_ON: Final = 1

# A scene holds this many rules at most.
RULES_PER_SCENE: Final = 12


def _number(number: int) -> int:
    """Check a relay or input number, which starts at 1 on the device."""
    if number < 1:
        raise ValueError("Numbers start at 1")
    return number - 1


def source_base(object_id: int) -> int:
    """Return the identifier of the first source of an object."""
    kind = object_id >> _KIND_SHIFT
    index = object_id & _INDEX_MASK
    return (kind << _SOURCE_SHIFT) + index * _SLOTS_PER_OBJECT


def ed3_relay_state(object_id: int, relay: int) -> int:
    """Return the source of the state of a relay of the device, numbered from 1."""
    return source_base(object_id) + _ED3_RELAY_STATE + _number(relay)


def ed3_pulse_state(object_id: int, pulse: int) -> int:
    """Return the source of the state of a pulse input, numbered from 1."""
    return source_base(object_id) + _ED3_PULSE_STATE + _number(pulse)


def x8r_relay_state(object_id: int, relay: int) -> int:
    """Return the source of the state of a relay of an X-8R, numbered from 1."""
    return source_base(object_id) + _X8R_RELAY_STATE + _number(relay)


def push_send(object_id: int) -> int:
    """Return the target a rule uses to send a push."""
    return source_base(object_id) + _PUSH_SEND


def variable(source: int) -> str:
    """Return the text the device replaces by the value of a source in a push."""
    return f"${source}$"

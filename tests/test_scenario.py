"""Tests of the identifiers used by the scenario engine."""

from __future__ import annotations

import pytest

from custom_components.gce_ecodevices3 import scenario

ED3 = 1245184
X8R = 4259840
PUSH = 1179648


@pytest.mark.parametrize(
    ("object_id", "expected"),
    [
        (ED3, 159383552),
        (X8R, 545259520),
        (PUSH, 150994944),
        (1048576, 134217728),  # teleinformation
        (851993, 109055104),  # a counter that is not the first of its kind
    ],
)
def test_source_base(object_id: int, expected: int) -> None:
    """The first source of an object matches what the device uses."""
    assert scenario.source_base(object_id) == expected


def test_sources_of_the_device() -> None:
    """Relays and inputs of the device are numbered from 1."""
    assert scenario.ed3_relay_state(ED3, 1) == 159383584
    assert scenario.ed3_relay_state(ED3, 2) == 159383585
    assert scenario.ed3_pulse_state(ED3, 1) == 159383576
    assert scenario.ed3_pulse_state(ED3, 4) == 159383579


def test_sources_of_an_x8r() -> None:
    """Relays of an extension are numbered from 1."""
    assert scenario.x8r_relay_state(X8R, 1) == 545259536
    assert scenario.x8r_relay_state(X8R, 8) == 545259543


def test_push_target_and_variable() -> None:
    """A rule sends a push by its target; a push names a value by a variable."""
    assert scenario.push_send(PUSH) == 150994944
    assert scenario.variable(159383585) == "$159383585$"


@pytest.mark.parametrize(
    "source", [scenario.ed3_relay_state, scenario.ed3_pulse_state, scenario.x8r_relay_state]
)
def test_numbers_start_at_one(source: object) -> None:
    """A number below 1 is refused instead of naming another value."""
    assert callable(source)
    with pytest.raises(ValueError, match="start at 1"):
        source(ED3, 0)

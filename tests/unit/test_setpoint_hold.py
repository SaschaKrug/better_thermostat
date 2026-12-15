"""Setpoint hold: the decision on its own (utils/setpoint_hold.py)."""

import pytest

from custom_components.better_thermostat.utils.setpoint_hold import (
    SETPOINT_HOLD_AIRING_S,
    SETPOINT_HOLD_INTERVAL_S,
    SETPOINT_HOLD_REVERSAL_K,
    WRITE,
    WRITE_WITH_MARGIN,
    setpoint_hold_verdict,
)

LONG_AGO = SETPOINT_HOLD_INTERVAL_S + 1


def _verdict(**overrides):
    args = {
        "commanded": 23.0,
        "wanted": 24.0,
        "heating": False,
        "heating_at_last_write": False,
        "last_direction": -1,
        "forced": False,
        "seconds_since_write": LONG_AGO,
    }
    args.update(overrides)
    return setpoint_hold_verdict(**args)


def test_a_rise_while_not_heating_is_held_without_a_retry():
    """The setpoint the TRV has keeps the valve at least as closed."""
    verdict = _verdict(wanted=24.0)
    assert verdict.hold
    assert verdict.retry_in == 0.0


def test_a_fall_while_not_heating_is_written_with_a_margin():
    """The next small step down then finds the TRV there already."""
    assert _verdict(wanted=22.0) == WRITE_WITH_MARGIN
    assert WRITE_WITH_MARGIN.lower_by > 0


def test_the_fall_that_ends_heating_is_written_as_asked():
    """The margin is for a room that was idle before."""
    assert _verdict(wanted=22.0, heating_at_last_write=True) == WRITE


def test_a_rise_after_a_restart_is_held_while_not_heating():
    """The setpoint the TRV reported keeps its valve at least as closed."""
    verdict = _verdict(heating_at_last_write=None, seconds_since_write=None)
    assert verdict.hold
    assert verdict.retry_in == 0.0


@pytest.mark.parametrize("overrides", [{"wanted": 22.0}, {"heating": True}])
def test_every_other_first_write_after_a_restart_goes_out(overrides):
    assert (
        _verdict(heating_at_last_write=None, seconds_since_write=None, **overrides)
        == WRITE
    )


def test_a_fall_right_after_an_airing_waits_for_the_room_to_settle():
    verdict = _verdict(wanted=22.0, seconds_since_airing=60.0)
    assert verdict.hold
    assert verdict.retry_in == pytest.approx(SETPOINT_HOLD_AIRING_S - 60.0)


def test_the_wait_after_an_airing_ends():
    assert (
        _verdict(wanted=22.0, seconds_since_airing=SETPOINT_HOLD_AIRING_S)
        == WRITE_WITH_MARGIN
    )


def test_heating_that_starts_right_after_an_airing_goes_out_at_once():
    assert _verdict(heating=True, wanted=28.0, seconds_since_airing=1.0) == WRITE


def test_a_fall_while_not_heating_waits_for_the_interval():
    verdict = _verdict(wanted=22.0, seconds_since_write=300.0)
    assert verdict.hold
    assert verdict.retry_in == pytest.approx(SETPOINT_HOLD_INTERVAL_S - 300.0)


@pytest.mark.parametrize(
    ("last_direction", "wanted", "held"),
    [
        (1, 24.0, False),  # same direction
        (1, 22.0, True),  # reversal by 1 K
        (1, 23.0 - SETPOINT_HOLD_REVERSAL_K, False),  # reversal by the threshold
        (-1, 24.0, True),  # reversal upwards by 1 K
        (0, 22.0, False),  # no direction yet
    ],
)
def test_a_heating_setpoint_reverses_only_past_the_threshold(
    last_direction, wanted, held
):
    verdict = _verdict(
        heating=True,
        heating_at_last_write=True,
        last_direction=last_direction,
        wanted=wanted,
    )
    assert verdict.hold is held


@pytest.mark.parametrize(
    "overrides",
    [
        {"forced": True},
        {"commanded": None},
        {"heating": True},  # switch from not heating to heating
        {"heating_at_last_write": None, "heating": True},  # first write
    ],
)
def test_nothing_is_held_when_the_write_matters(overrides):
    """User change, safety write before, first write, heating switch."""
    assert _verdict(seconds_since_write=10.0, **overrides) == WRITE


def test_an_unchanged_setpoint_is_not_the_hold_s_business():
    assert _verdict(wanted=23.0) == WRITE

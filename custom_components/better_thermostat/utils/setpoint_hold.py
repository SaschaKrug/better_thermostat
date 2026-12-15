"""Setpoint hold: leave a TRV's setpoint alone while the change is noise.

Target Temperature Based calibration derives the TRV setpoint from the room
temperature and from the TRV's own reading. Both move in small steps (0.1 K
for most room sensors, 0.5 K for many TRVs), so the rounded setpoint flips
between two neighbouring values while the room itself does not change, and
every flip is a write. On a battery head each write wakes the radio, often
the display and sometimes the motor.

With the hold switched on for a TRV, a setpoint change that is not needed
for control waits:

* While the room is not heating, the TRV's job is to keep its valve shut.
  Only a lower setpoint is written; a rise is held, because the setpoint
  the TRV already has keeps the valve at least as closed. That holds after a
  restart as well, when the setpoint the TRV reports is all that is known.
* A setpoint lowered again while the room stays idle goes
  ``SETPOINT_HOLD_IDLE_MARGIN_K`` below the value asked for, so the next
  small step down finds the TRV there already.
* For ``SETPOINT_HOLD_AIRING_S`` after a window or door closed, a lower
  setpoint waits while the room is idle. The TRV's own reading is cold from
  the airing and the room often starts heating within minutes, which would
  replace the value right away.
* While the room is heating, the setpoint follows the controller in the
  direction it last moved. A reversal is written once it is at least
  ``SETPOINT_HOLD_REVERSAL_K`` away from the setpoint the TRV has.
* Writes the hold lets through keep ``SETPOINT_HOLD_INTERVAL_S`` apart; a
  write inside that time is deferred to the end of it, not dropped.

Nothing is held when the setpoint matters for more than the noise: the
first write, a write after the user changed the room's target or mode, a
write after the room switched between heating and not heating, and a write
after a safety-relevant one (frost floor, a device parked for an open window
or an off room). Safety-relevant writes themselves never reach the hold.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

# A heating setpoint reverses only once it is this far from the setpoint the
# TRV holds. Two steps of a TRV on a 1 K grid, four on a 0.5 K grid: the
# flip-flop between neighbouring values stays out, a real change of demand
# still goes through.
SETPOINT_HOLD_REVERSAL_K: Final = 2.0
# Minimum spacing of the writes the hold lets through. A quarter of an hour
# is short against the time a room takes to move by a tenth of a kelvin, and
# long against the bursts a radiator heating up or cooling down produces.
SETPOINT_HOLD_INTERVAL_S: Final = 900.0
# How far below the value asked for an idle room's next fall is written. One
# step of a TRV on a 1 K grid: enough to swallow the following step, small
# enough that the TRV can still trickle when its own reading drops.
SETPOINT_HOLD_IDLE_MARGIN_K: Final = 1.0
# How long after an airing an idle room's lower setpoint waits for the room to
# settle or start heating.
SETPOINT_HOLD_AIRING_S: Final = 300.0


@dataclass(frozen=True, slots=True)
class HoldVerdict:
    """What the hold decided about one setpoint write."""

    hold: bool
    # Seconds until the held value may go out; 0.0 when the hold waits for
    # the controller to ask for something else instead.
    retry_in: float = 0.0
    reason: str = ""
    # Kelvin a write that goes out is lowered by, 0.0 to write it as asked.
    lower_by: float = 0.0


WRITE: Final = HoldVerdict(hold=False)
WRITE_WITH_MARGIN: Final = HoldVerdict(hold=False, lower_by=SETPOINT_HOLD_IDLE_MARGIN_K)


def setpoint_hold_verdict(
    *,
    commanded: float | None,
    wanted: float,
    heating: bool,
    heating_at_last_write: bool | None,
    last_direction: int,
    forced: bool,
    seconds_since_write: float | None,
    seconds_since_airing: float | None = None,
    reversal_kelvin: float = SETPOINT_HOLD_REVERSAL_K,
    interval_seconds: float = SETPOINT_HOLD_INTERVAL_S,
) -> HoldVerdict:
    """Decide whether a setpoint change goes out now, later, or not at all.

    Parameters
    ----------
    commanded : float | None
        The setpoint last written to the TRV, or after a restart the one it
        reported; None when neither is known
    wanted : float
        The setpoint the control cycle asks for, on the device's grid
    heating : bool
        Whether the room is heating in this cycle
    heating_at_last_write : bool | None
        Whether the room was heating when ``commanded`` was written, None
        when that is not known
    last_direction : int
        +1 when the last written change raised the setpoint, -1 when it
        lowered it, 0 when there is none
    forced : bool
        The write must go out: the user changed the room since the last
        write, or the last write was a safety-relevant one
    seconds_since_write : float | None
        Seconds since the last setpoint write, None when there was none
    seconds_since_airing : float | None
        Seconds since the room resumed after an open window or door, None
        when it did not
    reversal_kelvin : float
        Distance a heating setpoint needs to reverse its direction
    interval_seconds : float
        Minimum spacing of the writes the hold lets through

    Returns
    -------
    HoldVerdict
        ``WRITE`` to write now, otherwise the reason and when to try again
    """
    if forced or commanded is None:
        return WRITE
    delta = wanted - commanded
    if delta == 0:
        return WRITE
    if heating_at_last_write is None:
        # Nothing was written since the start. An idle room's rise is no more
        # needed than later on; everything else is the first write.
        if not heating and delta > 0:
            return HoldVerdict(hold=True, reason="not heating, setpoint would rise")
        return WRITE
    if heating != heating_at_last_write:
        return WRITE
    if not heating:
        if delta > 0:
            return HoldVerdict(hold=True, reason="not heating, setpoint would rise")
        if (
            seconds_since_airing is not None
            and seconds_since_airing < SETPOINT_HOLD_AIRING_S
        ):
            return HoldVerdict(
                hold=True,
                retry_in=SETPOINT_HOLD_AIRING_S - seconds_since_airing,
                reason="just aired",
            )
    elif (
        last_direction != 0
        and (delta > 0) != (last_direction > 0)
        and abs(delta) < reversal_kelvin
    ):
        return HoldVerdict(hold=True, reason="heating, reversal below threshold")
    if seconds_since_write is not None and seconds_since_write < interval_seconds:
        return HoldVerdict(
            hold=True,
            retry_in=interval_seconds - seconds_since_write,
            reason="minimum interval",
        )
    return WRITE if heating else WRITE_WITH_MARGIN

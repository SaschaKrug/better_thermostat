"""Steady setpoint: keep a TRV on one setpoint and correct it only on drift.

A TRV regulates on its own reading, which sits near the radiator and runs
above the room by an amount that depends on how much heat the room needs. That
amount moves over days, with the weather, not over minutes. Recomputing the
setpoint from the TRV's momentary reading follows the radiator instead: every
step the radiator warms or cools is a write, and the TRV's own controller never
settles.

Here the setpoint is the room's target plus a learned lead, and nothing else.
The TRV opens and closes its valve by itself around that setpoint. The lead
moves by one step when the room's average over ``STEADY_WINDOW_S`` lies more
than ``STEADY_BAND_K`` off the target.

What says nothing about the lead is left out of the average:

* the time after an airing, until the room is back where it was, and after a
  change of the target, until the room is there. The setpoint stays as it is;
  the TRV sees the cold room itself
* the time the TRV can do no more: its valve is closed and the room is still
  too warm (sun, guests), or wide open and the room still too cold (boiler off)
* the ``STEADY_SETTLE_S`` after a correction, which a room needs to show it
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math
from typing import Final

from .advanced_flags import advanced_flag
from .const import CONF_SETPOINT_HOLD, CalibrationMode, CalibrationOutput
from .helpers import configured_calibration_mode, configured_calibration_output

# How far the room's average may lie off its target before the lead moves.
# One 0.5 K step moves the room by about 0.4 K, so a narrower band would let
# the correction overshoot into the next one.
STEADY_BAND_K: Final = 0.4
# An average this far off moves the lead by twice the usual correction.
STEADY_LARGE_DRIFT_K: Final = 0.8
# The usual correction, on TRVs with a finer step as well.
STEADY_CORRECTION_K: Final = 0.5
# How much observed time an average covers, and how long a correction settles.
STEADY_WINDOW_S: Final = 6 * 3600.0
STEADY_SETTLE_S: Final = 6 * 3600.0
# How long the room may take to get back to its target after an airing or a
# change of the target. One that is not back by then does need a correction.
STEADY_RECOVERY_S: Final = 8 * 3600.0
# How close to its drift before an airing a room counts as back. A door that
# opens many times a day would otherwise keep a drifted room from ever being
# corrected.
STEADY_RECOVERY_MARGIN_K: Final = 0.1
# The longest stretch one sample stands for: a gap in the cycles is not time
# the room was observed.
STEADY_MAX_SAMPLE_S: Final = 600.0
# The range of the lead, and the part of it a first estimate is taken from.
STEADY_LEAD_MIN_K: Final = -3.0
STEADY_LEAD_MAX_K: Final = 8.0
STEADY_ESTIMATE_MIN_K: Final = 1.0
STEADY_ESTIMATE_MAX_K: Final = 3.0
STEADY_ESTIMATE_DEFAULT_K: Final = 2.0
# A TRV that holds a room steady lets its own reading settle this far above its
# setpoint: the valve still open there is what the room loses.
STEADY_TRV_DROOP_K: Final = 1.5
# A reading this far above the setpoint finds the valve closed, one this far
# below finds it wide open.
STEADY_VALVE_CLOSED_K: Final = 2.5
STEADY_VALVE_OPEN_K: Final = 1.0


@dataclass(slots=True)
class SteadyState:
    """What is known about one TRV's lead.

    Only ``setpoint_lead`` is stored. The rest is the observation under way, in
    monotonic time, and starts over after a restart.
    """

    setpoint_lead: float | None = None
    target: float | None = None
    drift_integral: float = 0.0
    observed_seconds: float = 0.0
    last_sample: float | None = None
    settled_at: float | None = None
    # Since when the room is on its way back, and how far off its target it may
    # lie to count as back.
    recovering_since: float | None = None
    recovery_band: float = STEADY_BAND_K
    last_drift: float = 0.0

    def restart_observation(self) -> None:
        """Drop the average under way."""
        self.drift_integral = 0.0
        self.observed_seconds = 0.0
        self.last_sample = None


def uses_steady_setpoint(advanced: Mapping[str, object]) -> bool:
    """Whether a TRV with these settings is kept on a steady setpoint.

    That is the setpoint hold on a TRV whose setpoint would otherwise carry the
    plain difference between room and TRV reading. The other modes compute a
    demand of their own, which a steady setpoint would override.
    """
    return (
        advanced_flag(advanced, CONF_SETPOINT_HOLD)
        and configured_calibration_output(advanced)
        == CalibrationOutput.TARGET_TEMP_BASED
        and configured_calibration_mode(advanced) == CalibrationMode.DEFAULT
    )


def _on_grid(value: float, step: float) -> float:
    return round(round(value / step) * step, 2)


def estimate_setpoint_lead(
    *, room_temperature: float | None, trv_temperature: float | None, step: float
) -> float:
    """Estimate the lead of a TRV nothing is known about yet.

    One reading can be taken with the radiator cold or hot, so the estimate
    stays inside the range leads usually have; the drift does the rest.
    """
    if room_temperature is None or trv_temperature is None:
        return _on_grid(STEADY_ESTIMATE_DEFAULT_K, step)
    seen = trv_temperature - room_temperature - STEADY_TRV_DROOP_K
    return _on_grid(min(STEADY_ESTIMATE_MAX_K, max(STEADY_ESTIMATE_MIN_K, seen)), step)


def observe_drift(
    state: SteadyState,
    *,
    now: float,
    room_temperature: float,
    target: float,
    trv_temperature: float | None,
    step: float,
    airing: bool,
    observable: bool,
) -> bool:
    """Take one sample of the room and move the lead when it has drifted.

    Parameters
    ----------
    state : SteadyState
        The TRV's state with a known lead; updated in place
    now : float
        Monotonic time in seconds
    room_temperature : float
        The room's temperature
    target : float
        The room's heating target
    trv_temperature : float | None
        The TRV's own reading, None when it reports none
    step : float
        The TRV's setpoint step
    airing : bool
        Whether a window or door is open
    observable : bool
        Whether the room shows what the TRV does: the room sensor reports, the
        room is allowed to heat, and learning is not paused

    Returns
    -------
    bool
        Whether the lead changed
    """
    if state.setpoint_lead is None:
        return False
    target_moved = state.target is not None and state.target != target
    state.target = target
    if target_moved:
        state.restart_observation()
        state.recovering_since = now
        state.recovery_band = STEADY_BAND_K
    if airing:
        if state.recovering_since is None:
            state.recovery_band = max(
                STEADY_BAND_K, abs(state.last_drift) + STEADY_RECOVERY_MARGIN_K
            )
        state.recovering_since = now
        state.last_sample = None
        return False
    if not observable or not math.isfinite(room_temperature):
        state.last_sample = None
        return False

    drift = target - room_temperature
    if state.recovering_since is not None:
        if (
            abs(drift) > state.recovery_band
            and now - state.recovering_since < STEADY_RECOVERY_S
        ):
            return False
        state.recovering_since = None
    state.last_drift = drift
    if state.settled_at is not None:
        if now < state.settled_at:
            return False
        state.settled_at = None

    if trv_temperature is not None:
        above_setpoint = trv_temperature - (target + state.setpoint_lead)
        if (drift < 0 and above_setpoint >= STEADY_VALVE_CLOSED_K) or (
            drift > 0 and above_setpoint <= -STEADY_VALVE_OPEN_K
        ):
            state.last_sample = None
            return False

    if state.last_sample is not None:
        elapsed = min(now - state.last_sample, STEADY_MAX_SAMPLE_S)
        state.drift_integral += drift * elapsed
        state.observed_seconds += elapsed
    state.last_sample = now
    if state.observed_seconds < STEADY_WINDOW_S:
        return False

    average = state.drift_integral / state.observed_seconds
    state.restart_observation()
    if abs(average) <= STEADY_BAND_K:
        return False
    correction = max(_on_grid(STEADY_CORRECTION_K, step), step)
    if abs(average) > STEADY_LARGE_DRIFT_K:
        correction *= 2
    moved = min(
        STEADY_LEAD_MAX_K,
        max(
            STEADY_LEAD_MIN_K, state.setpoint_lead + math.copysign(correction, average)
        ),
    )
    if moved == state.setpoint_lead:
        return False
    state.setpoint_lead = round(moved, 2)
    state.settled_at = now + STEADY_SETTLE_S
    return True

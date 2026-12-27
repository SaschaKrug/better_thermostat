"""Keeping a TRV on a steady setpoint and correcting it on drift."""

from unittest.mock import MagicMock

from homeassistant.components.climate.const import HVACAction, HVACMode
from homeassistant.const import UnitOfTemperature
import pytest

from custom_components.better_thermostat.calibration import (
    calculate_calibration_setpoint,
)
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.fsm.control_mode import (
    ControlMode,
    ControlModeState,
)
from custom_components.better_thermostat.utils.entry_schema import TrvAdvanced
from custom_components.better_thermostat.utils.state_manager import (
    StateManager,
    deserialize_steady,
    write_steady_state,
)
from custom_components.better_thermostat.utils.steady_setpoint import (
    STEADY_ESTIMATE_DEFAULT_K,
    STEADY_ESTIMATE_MAX_K,
    STEADY_ESTIMATE_MIN_K,
    STEADY_LEAD_MAX_K,
    STEADY_LEAD_MIN_K,
    STEADY_RECOVERY_S,
    STEADY_SETTLE_S,
    STEADY_WINDOW_S,
    SteadyState,
    estimate_setpoint_lead,
    observe_drift,
    uses_steady_setpoint,
)
from tests.factories import ThermostatStandIn, make_state, trv_record

TARGET = 20.0
CYCLE_S = 300.0
TRV = "climate.trv"
STEADY: TrvAdvanced = {
    "calibration": "target_temp_based",
    "calibration_mode": "default",
    "setpoint_hold": True,
}


class _Room:
    """Feeds one TRV's state with a sample every five minutes."""

    def __init__(self, setpoint_lead: float = 2.0, step: float = 0.5) -> None:
        self.state = SteadyState(setpoint_lead=setpoint_lead)
        self.step = step
        self.now = 0.0

    def run(
        self,
        seconds: float,
        room: float,
        *,
        trv: float | None = None,
        target: float = TARGET,
        airing: bool = False,
        observable: bool = True,
    ) -> int:
        """Return how often the lead moved in ``seconds`` at this temperature."""
        moves = 0
        for _ in range(int(seconds / CYCLE_S)):
            self.now += CYCLE_S
            moves += observe_drift(
                self.state,
                now=self.now,
                room_temperature=room,
                target=target,
                trv_temperature=trv,
                step=self.step,
                airing=airing,
                observable=observable,
            )
        return moves


@pytest.mark.parametrize(
    ("change", "steady"),
    [
        ({}, True),
        ({"setpoint_hold": False}, False),
        ({"calibration": "local_calibration_based"}, False),
        ({"calibration_mode": "tpi_calibration"}, False),
    ],
)
def test_the_hold_keeps_only_the_plain_setpoint_channel_steady(change, steady):
    """A mode that computes a demand of its own keeps the ordinary hold."""
    assert uses_steady_setpoint({**STEADY, **change}) is steady


@pytest.mark.parametrize(
    ("room", "trv", "expected"),
    [
        (20.0, 23.5, 2.0),
        (20.0, 20.0, STEADY_ESTIMATE_MIN_K),
        (17.0, 29.0, STEADY_ESTIMATE_MAX_K),
        (None, 23.5, STEADY_ESTIMATE_DEFAULT_K),
        (20.0, None, STEADY_ESTIMATE_DEFAULT_K),
    ],
)
def test_the_first_estimate(room, trv, expected):
    """It comes from the TRV's reading and stays inside the usual range."""
    assert (
        estimate_setpoint_lead(room_temperature=room, trv_temperature=trv, step=0.5)
        == expected
    )


@pytest.mark.parametrize("room", [19.65, 20.0, 20.35])
def test_a_room_inside_the_band_is_left_alone_for_days(room):
    """The setpoint does not move while the room holds its target."""
    assert _Room().run(5 * 24 * 3600, room) == 0


@pytest.mark.parametrize(
    ("room", "expected"), [(19.5, 2.5), (20.5, 1.5), (19.0, 3.0), (21.0, 1.0)]
)
def test_a_drifted_room_moves_the_lead_once(room, expected):
    """A drift takes one step, a large one two, and then settles."""
    held = _Room()
    assert held.run(STEADY_WINDOW_S - CYCLE_S, room) == 0
    assert held.run(STEADY_SETTLE_S, room) == 1
    assert held.state.setpoint_lead == expected


def test_a_coarse_step_is_kept():
    """A TRV on a 1 K grid is corrected by a whole step."""
    held = _Room(step=1.0)
    held.run(STEADY_WINDOW_S + CYCLE_S, 19.5)
    assert held.state.setpoint_lead == 3.0


@pytest.mark.parametrize(
    ("room", "limit"), [(18.0, STEADY_LEAD_MAX_K), (22.0, STEADY_LEAD_MIN_K)]
)
def test_the_lead_stays_in_range(room, limit):
    """A room the TRV cannot bring to its target does not run it away."""
    held = _Room()
    held.run(20 * 24 * 3600, room)
    assert held.state.setpoint_lead == limit


def test_after_an_airing_the_setpoint_stays_until_the_room_is_back():
    """The cold room after an airing is no drift."""
    held = _Room()
    held.run(3600, 20.0)
    assert held.run(1800, 18.0, airing=True) == 0
    assert held.run(STEADY_RECOVERY_S - CYCLE_S, 18.5) == 0
    assert held.state.observed_seconds < 3600
    assert held.run(24 * 3600, 20.0) == 0
    assert held.state.setpoint_lead == 2.0


def test_a_room_that_does_not_come_back_is_corrected():
    """The wait for the target is limited, so a low lead still gets raised."""
    held = _Room()
    held.run(1800, 18.0, airing=True)
    assert held.run(STEADY_RECOVERY_S + STEADY_WINDOW_S + CYCLE_S, 19.5) == 1
    assert held.state.setpoint_lead == 2.5


def test_a_door_in_constant_use_does_not_block_the_correction():
    """A room back at the drift it had before the door opened counts again."""
    held = _Room()
    moves = 0
    for _ in range(12):
        moves += held.run(3300, 19.5)
        moves += held.run(300, 19.5, airing=True)
    assert moves == 1


def test_a_new_target_is_no_drift():
    """The room gets time to follow a changed target."""
    held = _Room()
    held.run(STEADY_WINDOW_S - 3600, 19.5)
    assert held.run(STEADY_RECOVERY_S - CYCLE_S, 19.5, target=17.0) == 0
    assert held.state.setpoint_lead == 2.0


@pytest.mark.parametrize(
    ("room", "trv"),
    [
        (21.0, 24.5),  # valve closed, the sun heats
        (19.0, 21.0),  # valve wide open, the boiler is off
    ],
)
def test_a_trv_that_can_do_no_more_is_not_corrected(room, trv):
    """Moving the setpoint would not move the valve."""
    assert _Room().run(3 * 24 * 3600, room, trv=trv) == 0


def test_an_unobservable_room_is_not_corrected():
    """A lost room sensor, a paused learning or a room that may not heat."""
    assert _Room().run(3 * 24 * 3600, 18.0, observable=False) == 0


def test_a_gap_in_the_cycles_is_not_observed_time():
    """One sample after a long pause does not stand for the pause."""
    held = _Room()
    held.run(600, 18.0)
    held.now += 24 * 3600
    assert held.run(600, 18.0) == 0


def test_without_a_lead_nothing_is_observed():
    """The estimate comes first."""
    state = SteadyState()
    assert not observe_drift(
        state,
        now=0.0,
        room_temperature=18.0,
        target=TARGET,
        trv_temperature=None,
        step=0.5,
        airing=False,
        observable=True,
    )
    assert state == SteadyState()


def test_only_the_lead_is_stored():
    """The observation under way starts over after a restart."""
    held = _Room(setpoint_lead=2.5)
    held.run(3600, 19.5)
    stored = write_steady_state(held.state)
    assert stored == {"setpoint_lead": 2.5}
    assert deserialize_steady(stored) == SteadyState(setpoint_lead=2.5)
    assert deserialize_steady({"setpoint_lead": float("nan")}) == SteadyState()


@pytest.fixture
def bt():
    """Return a room at its target with one steady TRV."""
    room = ThermostatStandIn()
    room.name = "better_thermostat"
    room.device_name = "Test BT"
    room.unique_id = "bt"
    room.tolerance = 0.3
    room.attr_hvac_action = room.hvac_action = HVACAction.IDLE
    room.bt_hvac_mode = HVACMode.HEAT
    room.room_temperature = TARGET
    room.heat_target_temperature = TARGET
    room.contact_open = room.contact_sensed_open = False
    room.call_for_heat = True
    room.learning_held = False
    room.kernel_state = make_state()
    room.clock = FakeClock()
    room.hass = MagicMock()
    room.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    room.hass.states.get.return_value = None
    room.state_mgr = StateManager(MagicMock(), "steady")
    room.schedule_save_state = MagicMock()
    room.real_trvs = {
        TRV: trv_record(
            entity_id=TRV,
            advanced=STEADY,
            current_temperature=23.5,
            target_temp_step=0.5,
            min_temp=10.0,
            max_temp=30.0,
        )
    }
    return room


def test_the_setpoint_does_not_follow_the_radiator(bt):
    """Neither the TRV's reading nor the heating state moves it."""
    setpoints = set()
    for reading, action, room in (
        (23.5, HVACAction.IDLE, 20.0),
        (30.0, HVACAction.HEATING, 19.5),
        (20.0, HVACAction.IDLE, 20.6),
        (None, HVACAction.IDLE, 20.0),
    ):
        bt.real_trvs[TRV].current_temperature = reading
        bt.hvac_action = bt.attr_hvac_action = action
        bt.room_temperature = room
        setpoints.add(calculate_calibration_setpoint(bt, TRV))
        bt.clock.advance(CYCLE_S)
    assert setpoints == {22.0}
    bt.schedule_save_state.assert_called_once()


@pytest.mark.parametrize("mode", [ControlMode.SENSOR_FALLBACK, ControlMode.HOLD])
def test_a_lost_room_sensor_leaves_the_setpoint(bt, mode):
    """The TRV's own reading is no room temperature to correct on."""
    assert calculate_calibration_setpoint(bt, TRV) == 22.0
    bt.kernel_state = make_state(control_mode=ControlModeState(mode=mode))
    bt.room_temperature = 18.0
    for _ in range(200):
        bt.clock.advance(CYCLE_S)
        assert calculate_calibration_setpoint(bt, TRV) == 22.0


def test_a_new_target_moves_the_setpoint_with_it(bt):
    """The lead stays; the setpoint follows the target."""
    assert calculate_calibration_setpoint(bt, TRV) == 22.0
    bt.heat_target_temperature = 18.0
    assert calculate_calibration_setpoint(bt, TRV) == 20.0


def test_a_drift_moves_the_setpoint_and_is_saved(bt):
    """The corrected lead reaches the store."""
    calculate_calibration_setpoint(bt, TRV)
    bt.schedule_save_state.reset_mock()
    bt.room_temperature = 19.5
    for _ in range(int(STEADY_WINDOW_S / CYCLE_S) + 1):
        bt.clock.advance(CYCLE_S)
        calculate_calibration_setpoint(bt, TRV)
    assert calculate_calibration_setpoint(bt, TRV) == 22.5
    bt.schedule_save_state.assert_called_once()
    assert bt.state_mgr.state.steady[f"bt:{TRV}"].setpoint_lead == 2.5


def test_without_any_reading_there_is_no_estimate(bt):
    """The first setpoint waits for the TRV to report."""
    bt.real_trvs[TRV].current_temperature = None
    assert calculate_calibration_setpoint(bt, TRV) is None

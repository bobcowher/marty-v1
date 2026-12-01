import pytest

from core import robot
from core.calibration import (Calibration, CANCELLED, SAVED, STARTED,
                         GRIPPER_HOMING, GRIPPER_HOMED, GRIPPER_FAILED,
                         HOME_OUTSIDE_LIMITS)
from test_calibration import make_arm


def raw_at(deg, zero_raw=919):
    """Shoulder raw count for an angle (raw falls as the arm goes forward)."""
    return round(zero_raw - deg * 4096 / 360)


@pytest.fixture
def arm(tmp_path, monkeypatch):
    monkeypatch.setattr(robot, 'CALIBRATION_FILE', str(tmp_path / 'cal.json'))
    arm = make_arm([-1, 919, 2000, -1, -1], {})
    arm.get_position = lambda: None
    return arm


def run(cal, arm, readings):
    """Press Start once to begin, then once per {joint: raw} reading."""
    cal.press()
    for reading in readings:
        for j, raw in reading.items():
            arm.encoders[j] = raw
        cal.press()


def test_walks_each_joint_in_turn_then_saves(arm):
    said = []
    cal = Calibration(arm, say=said.append)
    run(cal, arm, [
        {1: 919}, {1: raw_at(-25)}, {1: raw_at(-60)}, {1: raw_at(55)},
        {2: 2000}, {2: 2100}, {2: 1900}, {2: 2200},
    ])
    assert said == [
        STARTED,
        "Shoulder joint, vertical", "Shoulder joint, home",
        "Shoulder joint, min limit", "Shoulder joint, max limit",
        "Elbow joint, vertical", "Elbow joint, home",
        "Elbow joint, min limit", "Elbow joint, max limit",
        SAVED,
    ]
    assert not cal.active
    saved = arm.load_calibration()
    assert saved[1]['zero_raw'] == 919
    assert saved[1]['home'] == pytest.approx(-25, abs=0.1)
    assert saved[1]['min_limit'] == pytest.approx(-60, abs=0.1)
    assert saved[1]['max_limit'] == pytest.approx(55, abs=0.1)
    assert saved[2]['zero_raw'] == 2000


def test_cancel_saves_nothing(arm):
    said = []
    cal = Calibration(arm, say=said.append)
    run(cal, arm, [{1: 919}, {1: raw_at(-25)}])
    cal.cancel()
    assert said[-1] == CANCELLED
    assert not cal.active
    assert arm.load_calibration() == {}


def test_lost_reading_cancels(arm):
    said = []
    cal = Calibration(arm, say=said.append)
    run(cal, arm, [{1: 919}, {1: -1}])
    assert said[-1] == CANCELLED
    assert not cal.active


def test_no_encoders_does_not_start(arm):
    arm.encoders = [-1] * 5
    said = []
    cal = Calibration(arm, say=said.append)
    cal.press()
    assert said == [] and not cal.active


def test_start_homes_the_gripper_before_the_joints(arm):
    arm.gripper = object()
    arm.home_gripper = lambda: True
    said = []
    Calibration(arm, say=said.append).press()
    assert said[:4] == [GRIPPER_HOMING, GRIPPER_HOMED, STARTED, "Shoulder joint, vertical"]


def test_failed_gripper_homing_is_said_and_joints_continue(arm):
    arm.gripper = object()
    arm.home_gripper = lambda: False
    said = []
    cal = Calibration(arm, say=said.append)
    cal.press()
    assert GRIPPER_FAILED in said and cal.active


def test_gripper_homes_even_with_no_joint_encoders(arm):
    arm.encoders = [-1] * 5
    calls = []
    arm.gripper = object()
    arm.home_gripper = lambda: calls.append(1) or True
    Calibration(arm, say=lambda s: None).press()
    assert calls == [1]


def test_without_a_gripper_calibration_says_nothing_new(arm):
    said = []
    Calibration(arm, say=said.append).press()
    assert said == [STARTED, "Shoulder joint, vertical"]


def test_press_reports_when_gripper_homing_blocked(arm):
    # main.py flushes button presses queued during the multi-second homing
    arm.gripper = object()
    arm.home_gripper = lambda: True
    cal = Calibration(arm, say=lambda s: None)
    assert cal.press() is True   # started: homing ran
    assert not cal.press()       # capture step: no homing


def test_press_without_a_gripper_reports_no_blocking(arm):
    assert not Calibration(arm, say=lambda s: None).press()


def test_home_outside_limits_redoes_the_joint_from_home(arm):
    said = []
    cal = Calibration(arm, say=said.append)
    # home -59.5 is within 1 deg of min -60: homing would stop short and never arrive
    run(cal, arm, [{1: 919}, {1: raw_at(-59.5)}, {1: raw_at(-60)}, {1: raw_at(55)}])
    assert said[-2:] == [HOME_OUTSIDE_LIMITS, "Shoulder joint, home"]
    run_more = [{1: raw_at(-25)}, {1: raw_at(-60)}, {1: raw_at(55)},
                {2: 2000}, {2: 2100}, {2: 1900}, {2: 2200}]
    for reading in run_more:
        for j, raw in reading.items():
            arm.encoders[j] = raw
        cal.press()
    assert said[-1] == SAVED
    assert arm.load_calibration()[1]['home'] == pytest.approx(-25, abs=0.1)

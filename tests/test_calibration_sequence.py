import pytest

from core import robot
from core.calibration import (Calibration, CANCELLED, CONFIRM_REZERO, SAVED,
                              GRIPPER_HOMING, GRIPPER_HOMED, GRIPPER_FAILED, prompt)
from test_calibration import make_arm


@pytest.fixture
def arm(tmp_path, monkeypatch):
    monkeypatch.setattr(robot, 'CALIBRATION_FILE', str(tmp_path / 'cal.json'))
    arm = make_arm([-1, 919, 2000, -1, -1], {})
    arm.get_position = lambda: None
    return arm


def calibrated(arm, joint, zero_raw):
    arm.save_calibration({joint: {'zero_raw': zero_raw}})


def test_begin_then_press_saves_only_that_joint(arm):
    calibrated(arm, 2, 1500)
    said = []
    cal = Calibration(arm, say=said.append)
    assert cal.begin(1) is None
    assert cal.active and cal.joint == 1 and arm.unlimited_joint == 1
    arm.encoders[1] = 930
    cal.press()
    assert said == [prompt(1), SAVED]
    assert not cal.active and arm.unlimited_joint is None
    saved = arm.load_calibration()
    assert saved[1]['zero_raw'] == 930
    assert saved[2]['zero_raw'] == 1500


def test_begin_refuses_joint_without_encoder(arm):
    cal = Calibration(arm, say=lambda s: None)
    assert "no encoder reading" in cal.begin(3)
    assert not cal.active and arm.unlimited_joint is None


def test_begin_refuses_while_active(arm):
    cal = Calibration(arm, say=lambda s: None)
    cal.begin(1)
    assert cal.begin(2) == "already calibrating"
    assert cal.joint == 1


def test_small_rezero_saves_on_first_press(arm):
    calibrated(arm, 1, 943)
    said = []
    cal = Calibration(arm, say=said.append)
    cal.begin(1)
    arm.encoders[1] = 943 + 50   # ~4.4 deg
    cal.press()
    assert said[-1] == SAVED
    assert arm.load_calibration()[1]['zero_raw'] == 993


def test_large_rezero_needs_second_press(arm):
    calibrated(arm, 1, 943)
    said = []
    cal = Calibration(arm, say=said.append)
    cal.begin(1)
    arm.encoders[1] = 943 + 200  # ~17.6 deg
    cal.press()
    assert said[-1] == CONFIRM_REZERO and cal.awaiting_confirm and cal.active
    assert arm.load_calibration()[1]['zero_raw'] == 943
    cal.press()
    assert said[-1] == SAVED and not cal.awaiting_confirm
    assert arm.load_calibration()[1]['zero_raw'] == 1143


def test_lost_reading_cancels(arm):
    said = []
    cal = Calibration(arm, say=said.append)
    cal.begin(1)
    arm.encoders[1] = -1
    cal.press()
    assert said[-1] == CANCELLED
    assert not cal.active and arm.unlimited_joint is None
    assert arm.load_calibration() == {}


def test_cancel_saves_nothing(arm):
    said = []
    cal = Calibration(arm, say=said.append)
    cal.begin(1)
    cal.cancel()
    assert said[-1] == CANCELLED and cal.message == CANCELLED
    assert not cal.active and arm.unlimited_joint is None
    assert arm.load_calibration() == {}


def test_press_when_idle_does_nothing(arm):
    said = []
    cal = Calibration(arm, say=said.append)
    cal.press()
    assert said == [] and not cal.active
    assert arm.load_calibration() == {}


def test_home_gripper_says_result(arm):
    arm.gripper = object()
    arm.home_gripper = lambda: True
    said = []
    assert Calibration(arm, say=said.append).home_gripper() is None
    assert said == [GRIPPER_HOMING, GRIPPER_HOMED]

    arm.home_gripper = lambda: False
    said.clear()
    Calibration(arm, say=said.append).home_gripper()
    assert said == [GRIPPER_HOMING, GRIPPER_FAILED]


def test_home_gripper_refused_while_calibrating(arm):
    arm.gripper = object()
    calls = []
    arm.home_gripper = lambda: calls.append(1) or True
    cal = Calibration(arm, say=lambda s: None)
    cal.begin(1)
    assert cal.home_gripper() == "already calibrating"
    assert calls == []


def test_home_gripper_without_gripper_is_an_error(arm):
    assert Calibration(arm, say=lambda s: None).home_gripper() == "no gripper connected"

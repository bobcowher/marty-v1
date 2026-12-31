import json
import math

import numpy as np
import pytest

from core import robot
from core.robot import Arm


def make_arm(encoders, calibration):
    arm = Arm.__new__(Arm)  # skip the serial port
    arm.encoders = encoders
    arm.calibration = calibration
    arm._read_state = lambda: None
    arm.gripper = None
    arm.unlimited_joint = None
    return arm


def test_raw_to_deg_wraps_across_zero():
    arm = make_arm([-1] * 5, {})
    assert arm.raw_to_deg(0, 4090, 10) == pytest.approx(-16 * 360 / 4096)
    assert arm.raw_to_deg(0, 10, 4090) == pytest.approx(16 * 360 / 4096)


def test_shoulder_behind_vertical_is_negative():
    # Real readings: vertical 919, home 1215 (raw rises going back)
    arm = make_arm([-1, 1215, -1, -1, -1], {1: {'zero_raw': 919}})
    pos = arm.joint_pos()
    assert pos[1] == pytest.approx(-296 * 360 / 4096)  # about -26 deg
    assert all(math.isnan(p) for i, p in enumerate(pos) if i != 1)


def test_home_action_drives_toward_home_then_stops():
    # Shoulder: positive action moves back, so forward is a negative action
    cal = {1: {'zero_raw': 919, 'home': -25.1}}
    behind = make_arm([-1, 919 + 500, -1, -1, -1], cal)  # ~-44 deg, behind home
    assert behind.home_action()[1] == pytest.approx(-robot.HOME_MAX_SPEED)  # forward, full speed

    ahead = make_arm([-1, 919 + 250, -1, -1, -1], cal)  # ~-22 deg, ahead of home
    assert robot.HOME_MIN_SPEED < ahead.home_action()[1] < robot.HOME_MAX_SPEED  # back, slowing

    at_home = make_arm([-1, 919 + 286, -1, -1, -1], cal)  # -25.1 deg
    assert at_home.home_action() is None


def test_home_action_stops_on_lost_encoder():
    arm = make_arm([-1, -1, -1, -1, -1], {1: {'zero_raw': 919, 'home': -25.1}})
    assert arm.home_action() is None


def test_save_calibration_merges(tmp_path, monkeypatch):
    monkeypatch.setattr(robot, 'CALIBRATION_FILE', str(tmp_path / 'cal.json'))
    arm = make_arm([-1] * 5, {0: robot._derive(0, 7)})
    arm.save_calibration({1: {'zero_raw': 1556}})
    loaded = arm.load_calibration()
    assert loaded[0]['zero_raw'] == 7 and loaded[1]['zero_raw'] == 1556


# Shoulder from the real calibration: forward is a negative action, back is positive
LIMITS = {1: {'zero_raw': 919, 'home': -25.1, 'min_limit': -63.8, 'max_limit': 59.9}}
FORWARD, BACK = -1.0, 1.0


def raw_at(deg):
    return round(919 - deg * 4096 / 360)


def shoulder_action(arm, speed):
    arm._limited = set()
    action = [0, speed, 0, 0, 0, 0]
    return arm._apply_limits(np.array(action, dtype=float))[1]


def test_limits_pass_through_away_from_limits():
    arm = make_arm([-1, raw_at(0), -1, -1, -1], LIMITS)
    assert shoulder_action(arm, FORWARD) == FORWARD
    assert shoulder_action(arm, BACK) == BACK


def test_limits_slow_near_and_block_at_forward_limit():
    near = make_arm([-1, raw_at(50), -1, -1, -1], LIMITS)
    assert shoulder_action(near, FORWARD) == -robot.LIMIT_SLOW_SPEED
    assert shoulder_action(near, BACK) == BACK  # moving away is never limited

    at = make_arm([-1, raw_at(59.5), -1, -1, -1], LIMITS)
    assert shoulder_action(at, FORWARD) == 0
    assert shoulder_action(at, BACK) == BACK


def test_limits_block_past_back_limit():
    past = make_arm([-1, raw_at(-66), -1, -1, -1], LIMITS)
    assert shoulder_action(past, BACK) == 0
    assert shoulder_action(past, FORWARD) == FORWARD


def test_limits_block_joint_without_reading():
    arm = make_arm([-1, -1, -1, -1, -1], LIMITS)
    assert shoulder_action(arm, FORWARD) == 0
    assert shoulder_action(arm, BACK) == 0


def test_load_derives_limits_and_home_from_zero(tmp_path, monkeypatch):
    path = tmp_path / 'cal.json'
    path.write_text('{"1": {"zero_raw": 943}, "2": {"zero_raw": 3875}}')
    monkeypatch.setattr(robot, 'CALIBRATION_FILE', str(path))
    cal = Arm.load_calibration()
    assert cal[1] == {'zero_raw': 943, 'min_limit': -52.3, 'max_limit': 102.7, 'home': -22.9}
    assert cal[2] == {'zero_raw': 3875, 'min_limit': -4.0, 'max_limit': 137.4, 'home': 0}
    assert 0 not in cal and 4 not in cal


def test_save_writes_only_zeros(tmp_path, monkeypatch):
    path = tmp_path / 'cal.json'
    monkeypatch.setattr(robot, 'CALIBRATION_FILE', str(path))
    arm = make_arm([-1] * 5, Arm.load_calibration())
    arm.save_calibration({3: {'zero_raw': 1858}})
    assert json.loads(path.read_text()) == {'3': {'zero_raw': 1858}}
    assert arm.calibration[3]['home'] == -51.9


def test_elbow_reads_positive_away_from_rest():
    arm = make_arm([-1, -1, 3875 + 100, -1, -1], {2: {'zero_raw': 3875}})
    assert arm.joint_pos()[2] == pytest.approx(100 * 360 / 4096)


def test_home_action_moves_spinner_before_shoulder():
    cal = {1: {'zero_raw': 919, 'home': -25.1}, 4: {'zero_raw': 0, 'home': 0}}
    arm = make_arm([-1, 919 + 500, -1, -1, 300], cal)
    a = arm.home_action()
    assert a[4] != 0 and a[1] == 0


def test_home_action_moves_to_next_joint_once_first_is_home():
    cal = {1: {'zero_raw': 919, 'home': -25.1}, 4: {'zero_raw': 0, 'home': 0}}
    arm = make_arm([-1, 919 + 500, -1, -1, 0], cal)
    a = arm.home_action()
    assert a[4] == 0 and a[1] != 0


def test_home_action_skips_joints_without_a_home():
    cal = {1: {'zero_raw': 919, 'home': -25.1}}   # base and spinner uncalibrated
    arm = make_arm([-1, 919 + 500, -1, -1, -1], cal)
    assert arm.home_action()[1] != 0


def test_unlimited_joint_lifts_limits_for_that_joint_only():
    cal = {1: robot._derive(1, 919), 2: robot._derive(2, 0)}
    shoulder_past_max = round(919 - 110 * 4096 / 360) % 4096
    elbow_past_max = round(140 * 4096 / 360)
    arm = make_arm([-1, shoulder_past_max, elbow_past_max, -1, -1], cal)
    arm._limited = set()
    arm.unlimited_joint = 1
    # Both actions push the angle further up (shoulder ACTION_SIGN -1, elbow +1)
    action = arm._apply_limits(np.array([0, -1.0, 1.0, 0, 0, 0]))
    assert action[1] == -1.0
    assert action[2] == 0


def test_old_format_elbow_entry_is_dropped(tmp_path, monkeypatch):
    # Before the one-time conversion the elbow's zero_raw is its old vertical
    # zero; under the new sign that reads ~-59 deg at rest and the limits are wrong
    path = tmp_path / 'cal.json'
    path.write_text('{"1": {"zero_raw": 943, "home": -22.9, "min_limit": -52.3, "max_limit": 102.7},'
                    ' "2": {"zero_raw": 454, "home": 59.3, "min_limit": -78.1, "max_limit": 65.1}}')
    monkeypatch.setattr(robot, 'CALIBRATION_FILE', str(path))
    cal = Arm.load_calibration()
    assert 2 not in cal
    assert cal[1]['zero_raw'] == 943 and cal[1]['home'] == -22.9


def test_calibrating_joint_freezes_without_reading():
    arm = make_arm([-1, -1, -1, -1, -1], {1: robot._derive(1, 919)})
    arm._limited = set()
    arm.unlimited_joint = 1
    action = arm._apply_limits(np.array([0, -1.0, 0, 0, 0, 0]))
    assert action[1] == 0


def spinner_arm(deg):
    arm = make_arm([-1, -1, -1, -1, round(deg * 4096 / 360)], {4: robot._derive(4, 0)})
    arm._limited = set()
    return arm


def test_spinner_runs_full_speed_until_near_its_limit():
    # Robert: quickly reaching 90 deg is a win, so no wide slow zone
    action = spinner_arm(60)._apply_limits(np.array([0, 0, 0, 0, 1.0, 0]))
    assert action[4] == 1.0


def test_spinner_brakes_to_what_it_can_stop_in():
    # 5 deg short of the limit (and still): no faster than it can stop in the room
    # left at the firmware's deceleration. The full stale-encoder case is simulated
    # in test_step.py.
    arm = spinner_arm(85)
    action = arm._apply_limits(np.array([0, 0, 0, 0, 1.0, 0]))
    assert 0 < action[4] < 1.0
    v = robot.joint_speed_deg_s(4, action[4])
    assert v * v / (2 * robot.ACCEL_DEG_S2[4]) <= 5 - robot.LIMIT_MARGIN_DEG + 0.01


class OpeningGripper:
    def __init__(self, goal, limits=(100, 900)):
        self.goal, self.limits = goal, limits


def test_home_opens_the_gripper():
    arm = make_arm([-1, 943 + 261, -1, -1, -1], {1: robot._derive(1, 943)})  # shoulder at home (-22.9)
    arm.gripper = OpeningGripper(goal=500)
    action = arm.home_action()
    assert action is not None and action[5] == -1 and not any(action[:5])


def test_home_opens_the_gripper_with_no_joints_calibrated():
    arm = make_arm([-1] * 5, {})
    arm.gripper = OpeningGripper(goal=500)
    assert arm.home_action()[5] == -1


def test_home_is_done_once_the_gripper_is_open():
    arm = make_arm([-1] * 5, {})
    arm.gripper = OpeningGripper(goal=100)
    assert arm.home_action() is None


def test_home_leaves_an_unhomed_gripper_alone():
    arm = make_arm([-1] * 5, {})
    arm.gripper = OpeningGripper(goal=500, limits=None)
    assert arm.home_action() is None


def test_home_gives_up_on_a_gripper_that_cannot_open():
    # No 12 V, a blocked jaw or a lost servo: the goal stops moving. Homing must
    # still finish instead of running until a stick cancels it.
    arm = make_arm([-1] * 5, {})
    arm.gripper = OpeningGripper(goal=500)  # nothing ever moves it
    results = [arm.home_action() for _ in range(robot.GRIPPER_HOME_STALL_LOOPS + 2)]
    assert results[0][5] == -1
    assert results[-1] is None


def test_home_gives_up_on_a_lost_gripper():
    arm = make_arm([-1] * 5, {})
    arm.gripper = OpeningGripper(goal=500)
    arm.gripper._lost = True
    assert arm.home_action() is None


# Elbow at rest pins the spinner (Robert 2026-12-07): it needs the elbow out ~10 deg first
ELBOW_SPINNER_CAL = {2: {'zero_raw': 3875, 'home': 0.0}, 4: {'zero_raw': 0, 'home': 0}}
DEG = 4096 / 360


def test_home_lifts_the_elbow_before_spinning_when_the_elbow_is_at_rest():
    arm = make_arm([-1, -1, 3875, -1, 300], ELBOW_SPINNER_CAL)
    a = arm.home_action()
    assert a[4] == 0
    assert a[2] == pytest.approx(robot.ACTION_SIGN[2] * robot.HOME_MIN_SPEED)   # away from rest, slowly


def test_home_spins_once_the_elbow_is_clear():
    clear = round(3875 + (robot.ELBOW_SPINNER_CLEARANCE_DEG + 0.5) * DEG)
    arm = make_arm([-1, -1, clear, -1, 300], ELBOW_SPINNER_CAL)
    a = arm.home_action()
    assert a[4] != 0 and a[2] == 0


def test_home_brings_the_elbow_back_after_the_spinner():
    clear = round(3875 + (robot.ELBOW_SPINNER_CLEARANCE_DEG + 0.5) * DEG)
    arm = make_arm([-1, -1, clear, -1, 0], ELBOW_SPINNER_CAL)        # spinner home
    a = arm.home_action()
    assert a[4] == 0 and np.sign(a[2]) == -robot.ACTION_SIGN[2]        # back toward rest


def test_no_elbow_lift_when_the_spinner_is_already_home():
    arm = make_arm([-1, -1, 3875, -1, 0], ELBOW_SPINNER_CAL)
    assert arm.home_action() is None


def test_ready_to_home_waits_for_every_homed_joint_to_read():
    # At boot the Mega resets and sends no STATE for a second or two; homing then would
    # read "no encoder" and stop at once
    cal = {1: {'zero_raw': 919, 'home': -25.1}, 4: {'zero_raw': 0, 'home': 0}, 0: {'zero_raw': 5}}
    assert not make_arm([-1, -1, -1, -1, -1], cal).ready_to_home()
    assert not make_arm([-1, 919, -1, -1, -1], cal).ready_to_home()     # spinner not read yet
    assert make_arm([-1, 919, -1, -1, 10], cal).ready_to_home()         # base has no home: not needed
    assert not make_arm([-1, 919, -1, -1, 10], {}).ready_to_home()      # nothing to home


# Tilt at or past home toward -90 also pins the spinner (Robert 2026-12-07): before the
# spinner homes, tilt goes 10 deg straighter than home (-41.9)
WRIST_CAL = {2: {'zero_raw': 3875, 'home': 0.0}, 3: {'zero_raw': 1000, 'home': -51.9}, 4: {'zero_raw': 0, 'home': 0}}


def tilt_raw(deg):
    return round(1000 + robot.ANGLE_SIGN[3] * deg * DEG) % 4096


def test_home_straightens_the_wrist_before_the_spinner_when_tilt_is_past_home():
    arm = make_arm([-1, -1, 3875, tilt_raw(-80), 300], WRIST_CAL)
    assert arm.joint_pos()[3] == pytest.approx(-80, abs=0.1)
    a = arm.home_action()
    assert a[4] == 0 and a[2] == 0
    assert np.sign(a[3]) == robot.ACTION_SIGN[3]           # toward straight, i.e. up from -80


def test_tilt_at_home_still_straightens_10_deg_before_the_spinner():
    arm = make_arm([-1, -1, 3875, tilt_raw(-51.9), 300], WRIST_CAL)
    a = arm.home_action()
    assert a[4] == 0 and a[2] == 0
    assert np.sign(a[3]) == robot.ACTION_SIGN[3]


def test_tilt_just_short_of_the_clearance_keeps_straightening():
    arm = make_arm([-1, -1, 3875, tilt_raw(-43), 300], WRIST_CAL)
    a = arm.home_action()
    assert np.sign(a[3]) == robot.ACTION_SIGN[3] and a[2] == 0


def test_tilt_past_the_clearance_goes_on_to_the_elbow_lift():
    arm = make_arm([-1, -1, 3875, tilt_raw(-41), 300], WRIST_CAL)
    a = arm.home_action()
    assert a[3] == 0 and a[2] != 0


def test_tilt_on_the_loose_side_of_home_waits_its_turn():
    arm = make_arm([-1, -1, 3875, tilt_raw(-20), 300], WRIST_CAL)
    a = arm.home_action()
    assert a[3] == 0 and a[2] != 0


def test_tilt_past_home_with_the_spinner_home_follows_the_normal_order():
    arm = make_arm([-1, -1, 3875 + 200, tilt_raw(-80), 0], WRIST_CAL)   # elbow out, spinner home
    a = arm.home_action()
    assert a[2] != 0 and a[3] == 0                          # elbow before tilt, as HOME_ORDER says


# A failed grasp can leave the gripper pressed on the table, and then the spinner can't turn
# (Robert 2026-12-14): before the spinner homes, a shoulder leaning forward past 20 deg comes
# back to 20, lifting the gripper off.
SHOULDER_CAL = {1: {'zero_raw': 919, 'home': -22.3}, 2: {'zero_raw': 3875, 'home': 0.0},
                3: {'zero_raw': 1000, 'home': -51.9}, 4: {'zero_raw': 0, 'home': 0}}


def shoulder_raw(deg):
    return round(919 + robot.ANGLE_SIGN[1] * deg * DEG) % 4096


def test_home_pulls_a_forward_shoulder_back_before_the_spinner():
    arm = make_arm([-1, shoulder_raw(38), 3875, tilt_raw(-80), 300], SHOULDER_CAL)
    assert arm.joint_pos()[1] == pytest.approx(38, abs=0.1)
    a = arm.home_action()
    assert a[4] == 0 and a[3] == 0 and a[2] == 0
    assert np.sign(a[1]) == -robot.ACTION_SIGN[1]          # back, toward negative


def test_shoulder_back_past_the_clearance_goes_on_to_the_wrist():
    arm = make_arm([-1, shoulder_raw(19), 3875, tilt_raw(-80), 300], SHOULDER_CAL)
    a = arm.home_action()
    assert a[1] == 0 and np.sign(a[3]) == robot.ACTION_SIGN[3]


def test_forward_shoulder_with_the_spinner_home_follows_the_normal_order():
    arm = make_arm([-1, shoulder_raw(38), 3875, tilt_raw(-51.9), 0], SHOULDER_CAL)
    a = arm.home_action()
    assert np.sign(a[1]) == -robot.ACTION_SIGN[1]          # shoulder is next in HOME_ORDER anyway
    assert a[1] == pytest.approx(-robot.ACTION_SIGN[1] * robot.HOME_MAX_SPEED)  # all the way home, not to 20


def test_homing_that_loses_an_encoder_says_so():
    # 2026-12-25: with the wrist-rotate encoder out, homing gave up but was counted as done
    cal = {1: {'zero_raw': 919, 'home': -25.1}, 4: {'zero_raw': 0, 'home': 0}}
    arm = make_arm([-1, 919 + 286, -1, -1, -1], cal)
    assert arm.home_action() is None
    assert arm.home_error == 'no encoder reading on Wrist rotate'

    arm.encoders[4] = 0
    assert arm.home_action() is None
    assert arm.home_error is None  # home for real


def test_homing_with_nothing_calibrated_is_not_home():
    arm = make_arm([-1] * 5, {})
    assert arm.home_action() is None
    assert arm.home_error == 'no joint has a saved zero'


def test_a_leftover_encoder_table_is_ignored_and_not_saved_again(tmp_path, monkeypatch):
    """The base had a table until 2026-12-30; an old calibration.json must not bring it back."""
    path = tmp_path / 'calibration.json'
    monkeypatch.setattr(robot, 'CALIBRATION_FILE', str(path))
    path.write_text('{"0": {"zero_raw": 100, "table": [[0, 0.0], [4000, 90.0]]}}')
    arm = make_arm([1124, -1, -1, -1, -1], Arm.load_calibration())
    assert arm.joint_pos()[0] == pytest.approx(90.0)
    arm.save_calibration({1: {'zero_raw': 943}})
    assert path.read_text().count('table') == 0


# 2026-12-31: the spinner rested on homing's 1 deg line and its reading flickered across it,
# so homing lifted the elbow to clear the spinner, then brought it home, several times a
# second for minutes. The spinner is now corrected once per homing (Robert): once it has
# read home, homing moves on and never goes back to it, even if it gets knocked.
ON_THE_LINE, OVER_THE_LINE = 11, 13      # raw counts: 0.97 and 1.14 deg


def homing_arm(elbow_deg, spinner_raw):
    arm = make_arm([-1, -1, round(3875 + elbow_deg * DEG) % 4096, -1, spinner_raw], ELBOW_SPINNER_CAL)
    arm.now = 0.0
    arm.clock = lambda: arm.now
    return arm


def next_home_action(arm, spinner_raw, dt=0.02):
    arm.now += dt
    arm.encoders[4] = spinner_raw
    return arm.home_action()


def simulate_homing(elbow_deg, spinner_deg, flicker_deg=0.0, latency_s=0.2, seconds=60, dt=0.02):
    """Home a simulated elbow and spinner with late encoders; the spinner's reading alternates
    by flicker_deg every 0.1 s. Returns (elbow directions, final spinner angle, finished)."""
    arm = homing_arm(elbow_deg, 0)
    true, history, ways = {2: elbow_deg, 4: spinner_deg}, [], []
    for i in range(int(seconds / dt)):
        history.append(dict(true))
        seen = history[max(0, len(history) - 1 - round(latency_s / dt))]
        noise = flicker_deg if i // 5 % 2 == 0 else 0
        arm.encoders[2] = round(3875 + robot.ANGLE_SIGN[2] * seen[2] * DEG) % 4096
        arm.encoders[4] = round(robot.ANGLE_SIGN[4] * (seen[4] + noise) * DEG) % 4096
        arm.now += dt
        a = arm.home_action()
        if a is None:
            return ways, true[4], True
        if a[2]:
            ways.append(np.sign(a[2]) * robot.ACTION_SIGN[2])
        true[2] += np.sign(a[2]) * robot.ACTION_SIGN[2] * abs(a[2]) * 33 * dt    # ~5 deg/s at 0.15
        true[4] += np.sign(a[4]) * robot.ACTION_SIGN[4] * robot.joint_speed_deg_s(4, abs(a[4])) * dt
    return ways, true[4], False


def test_a_spinner_flickering_on_the_home_line_cannot_bounce_the_elbow():
    ways, _, finished = simulate_homing(5.5, -0.97, flicker_deg=-0.17)
    assert finished
    assert ways[0] > 0 > ways[-1]
    assert sum(x != y for x, y in zip(ways, ways[1:])) == 1   # out to clear the spinner, then home


@pytest.mark.parametrize('start', [90, 30, 5, -5, -60])
def test_a_spinner_that_coasts_past_home_is_brought_back(start):
    _, spinner, finished = simulate_homing(robot.ELBOW_SPINNER_CLEARANCE_DEG + 2, start)
    assert finished and abs(spinner) <= robot.HOME_TOLERANCE_DEG + 0.1


def test_a_spinner_knocked_after_it_was_home_does_not_stop_homing():
    arm = homing_arm(5.5, 0)
    assert np.sign(next_home_action(arm, 0)[2]) == -robot.ACTION_SIGN[2]
    a = next_home_action(arm, 300)                            # knocked 26 deg
    assert a[4] == 0 and np.sign(a[2]) == -robot.ACTION_SIGN[2]
    arm.encoders[2] = 3875                                    # elbow gets to rest
    assert next_home_action(arm, 300) is None
    assert arm.home_error is None


def test_a_spinner_off_home_is_corrected_until_it_reads_home():
    arm = homing_arm(robot.ELBOW_SPINNER_CLEARANCE_DEG + 1, 300)
    for raw in (300, 200, 100, OVER_THE_LINE):
        a = next_home_action(arm, raw)
        assert a[4] != 0 and a[2] == 0
    assert not any(next_home_action(arm, ON_THE_LINE))        # home: hold still while it settles
    assert next_home_action(arm, ON_THE_LINE, dt=robot.SPINNER_SETTLE_S + 0.01)[2] != 0   # then the elbow


def test_the_next_homing_corrects_the_spinner_again():
    arm = homing_arm(robot.ELBOW_SPINNER_CLEARANCE_DEG + 1, 0)
    assert next_home_action(arm, 0)[4] == 0
    a = next_home_action(arm, 300, dt=robot.HOMING_GAP_S + 0.1)
    assert a[4] != 0 and a[2] == 0

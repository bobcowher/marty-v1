"""An off-centre encoder magnet: a table of [raw, true degrees] straightens its readings."""
import json
import math

import numpy as np
import pytest

from core import robot
from core.calibration import Calibration
from core.robot import Arm
from tools import base_sweep
from tools.base_sweep import build_table
from tools.check_home import home_problems

ZERO = 228  # marty's base, 2026-12-24
STEPS_PER_DEG = 130.2  # marty's base, measured 2026-12-25


def raw_at(deg):
    """An off-centre base like marty's: a real 70 left reads ~89, a real 110 right ~-89."""
    a = math.radians(deg)
    read = deg + 20.0 * (1 - math.cos(a))
    return round(ZERO + read * 4096 / 360) % 4096


def sweep(lo=-100, hi=100, every=5):
    """(steps, raw) samples; positive steps turn the base right, which is negative degrees."""
    return [(-deg * STEPS_PER_DEG + 777, raw_at(deg)) for deg in range(lo, hi + 1, every)]


def steps_at(deg):
    return -deg * STEPS_PER_DEG + 777


TABLE = [[ZERO - 1000, -100.0], [ZERO, 0.0], [ZERO + 1000, 60.0]]


def make_arm(encoders, calibration):
    arm = Arm.__new__(Arm)  # skip the serial port
    arm.encoders = encoders
    arm.calibration = calibration
    arm._read_state = lambda: None
    arm.gripper = None
    arm.unlimited_joint = None
    arm._limited = set()
    arm.position = [0, 0, 0, 0, 0, 0]
    arm.get_position = lambda: None
    return arm


@pytest.fixture
def cal_file(tmp_path, monkeypatch):
    path = tmp_path / 'cal.json'
    monkeypatch.setattr(robot, 'CALIBRATION_FILE', str(path))
    return path


def test_table_interpolates_between_points():
    assert Arm.raw_to_deg(0, ZERO + 500, ZERO, TABLE) == pytest.approx(30)
    assert Arm.raw_to_deg(0, (ZERO - 500) % 4096, ZERO, TABLE) == pytest.approx(-50)


def test_past_the_table_angles_keep_growing():
    past = Arm.raw_to_deg(0, ZERO + 1100, ZERO, TABLE)
    assert past == pytest.approx(60 + 100 * 360 / 4096)
    past = Arm.raw_to_deg(0, (ZERO - 1100) % 4096, ZERO, TABLE)
    assert past == pytest.approx(-100 - 100 * 360 / 4096)


def test_zero_reads_zero_after_a_rezero():
    assert Arm.raw_to_deg(0, ZERO + 100, ZERO + 100, TABLE) == 0


def test_built_table_gives_real_angles():
    table = build_table(sweep(), steps_at(90), steps_at(-90))
    for deg in range(-98, 99, 7):
        assert Arm.raw_to_deg(0, raw_at(deg), ZERO, table) == pytest.approx(deg, abs=0.3)


def test_build_table_averages_repeat_visits():
    again = [(s + 20, r) for s, r in sweep()]  # nudged back and forth
    table = build_table(sweep() + again, steps_at(90), steps_at(-90))
    raws = [r for r, _ in table]
    assert raws == sorted(set(raws))
    assert Arm.raw_to_deg(0, raw_at(45), ZERO, table) == pytest.approx(45, abs=0.5)


def test_build_table_refuses_a_stalled_sweep():
    stalled = [(s, r if s < steps_at(0) else raw_at(0)) for s, r in sweep()]
    with pytest.raises(ValueError, match='did not follow'):
        build_table(stalled, steps_at(90), steps_at(-90))


def test_build_table_refuses_swapped_marks():
    with pytest.raises(ValueError, match='swapped'):
        build_table(sweep(), steps_at(-90), steps_at(90))


def test_right_limit_blocks_at_a_real_90():
    table = build_table(sweep(), steps_at(90), steps_at(-90))
    cal = {0: {**robot._derive(0, ZERO), 'table': table}}
    right = np.array([1.0, 0, 0, 0, 0, 0])
    assert make_arm([raw_at(-89.5), -1, -1, -1, -1], cal)._apply_limits(right.copy())[0] == 0
    assert make_arm([raw_at(-85), -1, -1, -1, -1], cal)._apply_limits(right.copy())[0] == robot.LIMIT_SLOW_SPEED


def test_table_survives_load_and_saving_another_joint(cal_file):
    cal_file.write_text(json.dumps({'0': {'zero_raw': ZERO, 'table': TABLE}, '1': {'zero_raw': 943}}))
    arm = make_arm([-1] * 5, Arm.load_calibration())
    arm.save_calibration({1: {'zero_raw': 950}})
    assert json.loads(cal_file.read_text()) == {'0': {'zero_raw': ZERO, 'table': TABLE}, '1': {'zero_raw': 950}}


def test_rezeroing_the_joint_keeps_its_table(cal_file):
    cal_file.write_text(json.dumps({'0': {'zero_raw': ZERO, 'table': TABLE}}))
    arm = make_arm([ZERO + 20, -1, -1, -1, -1], Arm.load_calibration())
    calibration = Calibration(arm, say=lambda text: None)
    calibration.begin(0)
    calibration.press()
    assert Arm.load_calibration()[0]['zero_raw'] == ZERO + 20
    assert Arm.load_calibration()[0]['table'] == TABLE


def test_rezero_confirm_measures_real_degrees(cal_file):
    # 150 counts is 13 deg by the encoder but 9 by the table: under the 10 deg confirm
    arm = make_arm([ZERO + 150, -1, -1, -1, -1], {0: {**robot._derive(0, ZERO), 'table': TABLE}})
    calibration = Calibration(arm, say=lambda text: None)
    calibration.begin(0)
    calibration.press()
    assert not calibration.awaiting_confirm


def test_check_home_uses_the_table():
    # 60 counts is 5.3 deg by the encoder, 3.6 by the table
    cal = {0: {**robot._derive(0, ZERO), 'table': TABLE}}
    assert not home_problems(cal, [ZERO + 60, -1, -1, -1, -1], tolerance=4.0)


class SimArm:
    """A base that turns when stepped: 150 steps per command, encoder off-centre."""

    def __init__(self):
        self.position = [777, 0, 0, 0, 0, 0]
        self.stops = 0

    @property
    def encoders(self):
        return [raw_at(-(self.position[0] - 777) / STEPS_PER_DEG)]

    def step(self, action):
        self.position[0] += int(150 * np.sign(action[0]))

    def stop(self):
        self.stops += 1

    def get_position(self):
        return self.position


@pytest.fixture
def no_waiting(monkeypatch):
    monkeypatch.setattr(base_sweep, 'SETTLE_S', 0)
    monkeypatch.setattr(base_sweep.time, 'sleep', lambda s: None)


def test_a_left_move_turns_left_and_samples_each_hop(no_waiting):
    arm, samples = SimArm(), []
    base_sweep.move(arm, 20, 777, samples)
    assert arm.position[0] == pytest.approx(steps_at(20), abs=4 * 150)
    assert len(samples) == 4 and arm.stops == 4


def test_a_move_stops_short_of_the_travel_cap(no_waiting):
    arm = SimArm()
    base_sweep.move(arm, -300, 777, [])
    assert -base_sweep.MAX_FROM_START_DEG - 1 <= -(arm.position[0] - 777) / STEPS_PER_DEG < -100


def test_a_base_that_does_not_move_is_stopped(no_waiting, monkeypatch):
    arm = SimArm()
    arm.step = lambda action: None
    clock = iter(range(10000))
    monkeypatch.setattr(base_sweep.time, 'monotonic', lambda: next(clock))
    with pytest.raises(RuntimeError, match="isn't moving"):
        base_sweep.hop(arm, 5)
    assert arm.stops == 1

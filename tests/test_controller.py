import numpy as np
import pytest

from pygame_controllers import State

from core import robot
from core.calibration import Calibration
from core.controller import action_from, on_disconnect, presses
from test_calibration import make_arm


def state(**kw):
    s = State(ready=True)
    buttons = kw.pop('buttons', {})
    for k, v in kw.items():
        setattr(s, k, v)
    s.buttons.update(buttons)
    return s


def test_up_on_left_stick_matches_old_sign():
    # Old code passed pygame's raw axis through: up was -1.0
    assert action_from(state(left_y=1.0))[1] == -1.0
    assert action_from(state(right_y=1.0))[2] == -1.0
    assert action_from(state(left_x=0.5))[0] == 0.5
    assert action_from(state(right_x=-0.5))[4] == -0.5


def test_weaker_axis_zeroed():
    a = action_from(state(left_x=0.8, left_y=0.3, right_x=0.2, right_y=0.9))
    assert a[0] == 0.8 and a[1] == 0
    assert a[2] == -0.9 and a[4] == 0


def test_tilt_and_gripper_buttons():
    a = action_from(state(buttons={'LB': True, 'RT': True}))
    assert a[3] == 1 and a[5] == 1
    a = action_from(state(buttons={'RB': True, 'LT': True}))
    assert a[3] == -1 and a[5] == -1


def test_not_ready_or_disconnected_is_none():
    assert action_from(state()) is None  # nothing held
    s = state(left_x=1.0)
    s.ready = False
    assert action_from(s) is None
    s = state(left_x=1.0)
    s.connected = False
    assert action_from(s) is None


class CountingRobot:
    def __init__(self):
        self.stops = 0

    def stop(self):
        self.stops += 1


def test_on_disconnect_stops_once_and_cancels_calibration(tmp_path, monkeypatch):
    monkeypatch.setattr(robot, 'CALIBRATION_FILE', str(tmp_path / 'cal.json'))
    arm = make_arm([-1, 919, -1, -1, -1], {})
    arm.get_position = lambda: None
    cal = Calibration(arm, say=lambda t: None)
    cal.begin(1)
    bot = CountingRobot()
    on_disconnect(bot, cal)
    assert bot.stops == 1
    assert not cal.active and arm.unlimited_joint is None


class FakePad:
    def __init__(self, latched):
        self.latched = set(latched)
        self.cleared = False

    def pressed(self, name):
        if name in self.latched:
            self.latched.discard(name)
            return True
        return False

    def clear_presses(self):
        self.latched.clear()
        self.cleared = True


def test_presses_while_not_ready_are_dropped():
    # Back before the sticks center must not start homing later on
    pad = FakePad({'Back'})
    s = state()
    s.ready = False
    assert presses(pad, s) == []
    assert pad.cleared
    assert presses(pad, state()) == []


def test_presses_when_ready():
    assert presses(FakePad({'Start', 'Back'}), state()) == ['Back', 'Start']

"""Marty's controls: gamepad State -> arm action.

Which button number is which lives in pygame-controllers (pads.py there), so
swapping pads changes nothing here.

    Left stick     base (x) / shoulder (y), the weaker axis zeroed
    Right stick    elbow (y) / wrist rotate (x), the weaker axis zeroed
    LB / RB        wrist tilt
    RT / LT        gripper, hold to move: RT closes, LT opens
    Start / Back   handled in main.py
"""
import numpy as np
from pygame_controllers import BUTTONS


def action_from(state):
    """[base, shoulder, elbow, tilt, spinner, gripper] in -1..1, or None when idle.

    None too while the pad is unplugged or its sticks haven't read centered yet.
    """
    if not state.connected or not state.ready:
        return None

    action = np.zeros(6)
    # State is up-positive; the arm was tuned on pygame's raw up-negative
    # axes, so y is negated to keep every joint moving the way it did.
    action[0] = state.left_x     # base
    action[1] = -state.left_y    # shoulder
    action[2] = -state.right_y   # elbow
    action[4] = state.right_x    # wrist rotate

    action[3] = state.buttons['LB'] - state.buttons['RB']  # wrist tilt; flipped back 2026-11-13 after the motor swap
    action[5] = state.buttons['RT'] - state.buttons['LT']  # gripper

    if np.all(action == 0):
        return None

    # Null out the weaker axis on each stick to prevent contamination
    if abs(action[0]) > abs(action[1]):
        action[1] = 0
    else:
        action[0] = 0
    if abs(action[2]) > abs(action[4]):
        action[4] = 0
    else:
        action[2] = 0
    return action


def presses(pad, state):
    """Buttons pressed since last time, in BUTTONS order.

    While the pad isn't live (unplugged, or sticks not yet centered) presses
    are dropped, not saved: a Back pressed then must not start homing later.
    """
    if not state.connected or not state.ready:
        pad.clear_presses()
        return []
    return [name for name in BUTTONS if pad.pressed(name)]


def on_disconnect(robot, calibration):
    """The pad went away: stop the arm and drop any calibration in progress."""
    print("Gamepad lost - arm stopped")
    robot.stop()
    if calibration.active:
        calibration.cancel()

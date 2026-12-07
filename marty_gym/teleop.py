"""Gamepad State -> marty's 6-dim action, shared by main.py (the robot's own pad) and
recorders on a client machine, so both pads drive the arm identically.

    Left stick     base (x) / shoulder (y), the weaker axis zeroed
    Right stick    elbow (y) / wrist rotate (x), the weaker axis zeroed
    LB / RB        wrist tilt
    RT / LT        gripper, hold to move: RT closes, LT opens

Takes any object shaped like pygame_controllers.State; this module never imports pygame.
"""
import numpy as np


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


def pad_info(pad_state, name):
    """The pad as the HUD shows it; just connected/name when unplugged."""
    if pad_state is None or not pad_state.connected:
        return {'connected': False, 'name': None}
    return {
        'connected': True,
        'ready': pad_state.ready,
        'name': name,
        'left_x': round(pad_state.left_x, 2),
        'left_y': round(pad_state.left_y, 2),
        'right_x': round(pad_state.right_x, 2),
        'right_y': round(pad_state.right_y, 2),
        'buttons': dict(pad_state.buttons),
        'dpad': list(pad_state.dpad),
    }

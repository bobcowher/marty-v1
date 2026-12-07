"""Marty's controls: gamepad State -> arm action.

Which button number is which lives in pygame-controllers (pads.py there), so
swapping pads changes nothing here.

    Left stick     base (x) / shoulder (y), the weaker axis zeroed
    Right stick    elbow (y) / wrist rotate (x), the weaker axis zeroed
    LB / RB        wrist tilt
    RT / LT        gripper, hold to move: RT closes, LT opens
    Start / Back   handled in main.py
"""
from pygame_controllers import BUTTONS

from marty_gym.teleop import action_from  # noqa: F401  (main.py and tests import it from here)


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

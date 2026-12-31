"""Calibration: pick one joint, jog it to its zero pose, lock it with Start.

Only the zero is captured; limits and home come from robot.JOINT_RANGES. The
dashboard picks the joint (begin), Start locks it (press), Back cancels. While
a joint is being calibrated its soft limits are off; the others stay on.
Every prompt goes through `say`, so it can be printed, sent to the voice
client, or spoken on the robot.
"""

from core.robot import JOINT_NAMES

ZERO_POSE = ['straight', 'vertical', 'rest', 'straight', 'straight']

# A new zero this far from the saved one needs a second Start press
REZERO_CONFIRM_DEG = 10.0

SAVED = "Zero saved"
CANCELLED = "Calibration cancelled"
CONFIRM_REZERO = "That is far from the old zero. Press Start again to confirm"
GRIPPER_HOMING = "Homing gripper"
GRIPPER_HOMED = "Gripper homed"
GRIPPER_FAILED = "Gripper homing failed. Gripper locked"
BASE_SLIP = "The base sensor has moved. Recording is blocked"  # core/sensor_watch.py
MOVING = "Moving"  # core/poses.py, before a move to a saved pose


def prompt(joint):
    return f"{JOINT_NAMES[joint]}: move to {ZERO_POSE[joint]}, then press Start"


# Everything main.py can say, so the voice can render it ahead of time
PHRASES = [prompt(j) for j in range(len(JOINT_NAMES))] + [
    SAVED, CANCELLED, CONFIRM_REZERO, GRIPPER_HOMING, GRIPPER_HOMED, GRIPPER_FAILED, BASE_SLIP, MOVING]


class Calibration:

    def __init__(self, arm, say=print):
        self.arm = arm
        self._say = say
        self.joint = None             # joint being calibrated, or None
        self.awaiting_confirm = False
        self.message = ""             # the last thing said

    @property
    def active(self):
        return self.joint is not None

    def say(self, text):
        self.message = text
        self._say(text)

    def begin(self, joint):
        """Start calibrating one joint. None if started, else why not."""
        if self.active:
            return "already calibrating"
        self.arm.get_position()
        if self.arm.encoders[joint] < 0:
            return f"no encoder reading on {JOINT_NAMES[joint]}"
        self.joint = joint
        self.awaiting_confirm = False
        self.arm.unlimited_joint = joint
        self.say(prompt(joint))
        return None

    def press(self):
        """Start pressed: lock the current reading as the joint's zero."""
        if not self.active:
            return
        self.arm.get_position()
        j = self.joint
        raw = self.arm.encoders[j]
        if raw < 0:
            print(f"CALIBRATE: lost encoder on joint {j}")
            self.cancel()
            return
        old = self.arm.calibration.get(j)
        if old is not None and not self.awaiting_confirm:
            moved = abs(self.arm.raw_to_deg(j, raw, old['zero_raw']))
            if moved > REZERO_CONFIRM_DEG:
                print(f"CALIBRATE: joint {j} new zero is {moved:.1f} deg from the old one")
                self.awaiting_confirm = True
                self.say(CONFIRM_REZERO)
                return
        self.arm.save_calibration({j: {'zero_raw': raw}})
        print(f"CALIBRATE: joint {j} zero_raw = {raw}")
        self._finish()
        self.say(SAVED)

    def cancel(self):
        """Back pressed: abandon calibration without saving anything."""
        self._finish()
        self.say(CANCELLED)

    def home_gripper(self):
        """Home the gripper (blocks for seconds). None if it ran, else why not."""
        if self.active:
            return "already calibrating"
        if self.arm.gripper is None:
            return "no gripper connected"
        self.say(GRIPPER_HOMING)
        self.say(GRIPPER_HOMED if self.arm.home_gripper() else GRIPPER_FAILED)
        return None

    def _finish(self):
        self.joint = None
        self.awaiting_confirm = False
        self.arm.unlimited_joint = None

"""Guided calibration, one joint at a time: vertical, home, min limit, max limit.

Start begins and then captures each step; Back cancels. Every prompt goes through
`say`, so it can be printed, sent to the voice client, or spoken on the robot.
Only joints with an encoder reading when calibration starts are walked through.
The gripper, if present, homes itself first (stalls into each hard stop).
"""
from core.robot import LIMIT_MARGIN_DEG

JOINT_NAMES = ['Base', 'Shoulder', 'Elbow', 'Wrist tilt', 'Wrist rotate']

# Left out of calibration even when their encoder reads. Wrist rotate (the
# spinner) moves ~8x faster than the homing/limit speeds were tuned for.
SKIP_JOINTS = {4}

# (calibration key, spoken name). zero_raw is the raw count at vertical; the
# rest are degrees from vertical. min is the back end, max the forward end.
STEPS = [
    ('zero_raw',  'vertical'),
    ('home',      'home'),
    ('min_limit', 'min limit'),
    ('max_limit', 'max limit'),
]

STARTED = "Calibration started"
SAVED = "Calibration saved"
CANCELLED = "Calibration cancelled"
GRIPPER_HOMING = "Homing gripper"
GRIPPER_HOMED = "Gripper homed"
GRIPPER_FAILED = "Gripper homing failed. Gripper locked"
HOME_OUTSIDE_LIMITS = "Home must be inside the limits. Again"


def prompt(joint, step):
    return f"{JOINT_NAMES[joint]} joint, {STEPS[step][1]}"


# Everything calibration can say, so the voice can render it ahead of time
PHRASES = [STARTED] + [prompt(j, s) for j in range(len(JOINT_NAMES)) for s in range(len(STEPS))] + [SAVED, CANCELLED, GRIPPER_HOMING, GRIPPER_HOMED, GRIPPER_FAILED, HOME_OUTSIDE_LIMITS]


class Calibration:

    def __init__(self, arm, say=print):
        self.arm = arm
        self.say = say
        self.joints = None  # joints to calibrate; None when not calibrating
        self.joint = 0      # index into self.joints
        self.step = 0       # index into STEPS
        self.captured = {}

    @property
    def active(self):
        return self.joints is not None

    def press(self):
        """Start pressed: begin calibrating, or capture the current step and prompt the next.

        Returns True when it blocked for gripper homing, so the caller can drop
        button presses queued meanwhile (a stale Start would capture a step).
        """
        self.arm.get_position()
        if not self.active:
            return self._start()

        j = self.joints[self.joint]
        key = STEPS[self.step][0]
        raw = self.arm.encoders[j]
        if raw < 0:
            print(f"CALIBRATE: lost encoder on joint {j}")
            self.cancel()
            return
        cal = self.captured.setdefault(j, {})
        cal[key] = raw if key == 'zero_raw' else round(self.arm.raw_to_deg(j, raw, cal['zero_raw']), 1)
        print(f"CALIBRATE: joint {j} {key} = {cal[key]}")

        self.step += 1
        if self.step == len(STEPS):
            lo, hi = sorted((cal['min_limit'], cal['max_limit']))
            if not lo + LIMIT_MARGIN_DEG < cal['home'] < hi - LIMIT_MARGIN_DEG:
                # Homing stops LIMIT_MARGIN_DEG short of a limit, so it would never arrive
                print(f"CALIBRATE: joint {j} home {cal['home']} not inside {lo}..{hi}, redoing from home")
                self.say(HOME_OUTSIDE_LIMITS)
                self.step = 1  # back to the home step; keep vertical
                self._prompt()
                return
            self.step = 0
            self.joint += 1
        if self.joint == len(self.joints):
            self._save()
        else:
            self._prompt()

    def cancel(self):
        """Back pressed: abandon calibration without saving anything."""
        self.joints = None
        self.captured = {}
        self.say(CANCELLED)

    def _start(self):
        # The gripper finds its own limits; it goes first, before the joint prompts
        if self.arm.gripper is not None:
            self.say(GRIPPER_HOMING)
            self.say(GRIPPER_HOMED if self.arm.home_gripper() else GRIPPER_FAILED)
            homed = True
        else:
            homed = False
        joints = [j for j, raw in enumerate(self.arm.encoders) if raw >= 0 and j not in SKIP_JOINTS]
        if not joints:
            print("CALIBRATE: no encoder readings, nothing to calibrate")
            return homed
        self.joints, self.joint, self.step, self.captured = joints, 0, 0, {}
        self.say(STARTED)
        self._prompt()
        return homed

    def _prompt(self):
        self.say(prompt(self.joints[self.joint], self.step))

    def _save(self):
        self.arm.save_calibration(self.captured)
        print(f"CALIBRATE: saved {self.captured}")
        self.joints = None
        self.captured = {}
        self.say(SAVED)

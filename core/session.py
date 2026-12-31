"""The demo-recording session, owned by main.py.

The dashboard and recorders' pads send commands; main.py publishes state() in every
state message, so a recorder that misses a message still sees the current phase.

    idle --start--> recording --done--> done_hold --held--> review --keep--> idle
    discard: recording | done_hold | review -> idle;  fumble toggles while recording

The recorder sends `held` once it has recorded the done steps.
"""
import math

from core.calibration import JOINT_NAMES

MAX_TASK_CHARS = 200

TRANSITIONS = {
    'start': ({'idle'}, 'recording'),
    'done': ({'recording'}, 'done_hold'),
    'held': ({'done_hold'}, 'review'),
    'keep': ({'review'}, 'idle'),
    'discard': ({'recording', 'done_hold', 'review'}, 'idle'),
    'fumble': ({'recording'}, 'recording'),
}


def start_error(arm, clients, gripper_required, slip=None):
    """Why a demo can't start now, or None. slip: core.sensor_watch's, None while the base sensor is fine."""
    if not clients:
        return "no recorder connected"
    pos = arm.joint_pos()
    for j, name in enumerate(JOINT_NAMES):
        if math.isnan(pos[j]):
            return f"{name} has no reading or zero"
    if gripper_required and (arm.gripper is None or arm.gripper.limits is None):
        return "gripper not homed"
    if slip:
        return "the base sensor moved: check the marks, then dismiss the alarm"
    return None


class Session:

    def __init__(self):
        self.task = ''
        self.phase = 'idle'
        self.episode = 0
        self.event_seq = 0
        self.last_event = None
        self.fumble = False

    def set_task(self, text):
        """None, or why the task wasn't changed."""
        if self.phase != 'idle':
            return f"can't change the task while {self.phase}"
        text = str(text).strip()
        if len(text) > MAX_TASK_CHARS:
            return f"task is {len(text)} characters; the limit is {MAX_TASK_CHARS}"
        self.task = text
        return None

    def command(self, name, start_error=lambda: None):
        """None if accepted, else why not (and nothing changes)."""
        if name not in TRANSITIONS:
            return f"unknown session command {name!r}"
        allowed, to = TRANSITIONS[name]
        if self.phase not in allowed:
            return f"can't {name} while {self.phase}"
        if name == 'start':
            if not self.task:
                return "no task set"
            error = start_error()
            if error:
                return error
            self.episode += 1
            self.fumble = False
        if name == 'fumble':
            self.fumble = not self.fumble
        self.phase = to
        self.event_seq += 1
        self.last_event = name
        return None

    def state(self):
        return {'task': self.task, 'phase': self.phase, 'episode': self.episode,
                'event_seq': self.event_seq, 'last_event': self.last_event, 'fumble': self.fumble}

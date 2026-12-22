"""Saved poses, the rules for moving to one, and the move itself.

A pose is five joint angles (degrees from zero); the gripper isn't part of it. A move picks
its route once, when it starts: if only the rules' direct joints differ it moves just those,
otherwise it folds to home (Arm's own joint homing, gripper left alone) and unfolds to the
pose one joint at a time. main.py steps it at 50 Hz, with the same soft limits as everything
else. Homing itself is not configurable here: it's the safety switch.
"""
import json
import math
import os
import re
import time

from core.calibration import JOINT_NAMES, MOVING
from core.robot import (ELBOW_SPINNER_CLEARANCE_DEG, HOME_MAX_SPEED, HOME_MIN_SPEED, HOME_ORDER,
                        HOME_TOLERANCE_DEG, LIMIT_MARGIN_DEG, TILT_SPINNER_CLEARANCE_DEG)
from marty_gym.protocol import MAX_BASE_OFFSET_DEG

POSES_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'poses.json')
COMMANDS = ('save_pose', 'delete_pose', 'set_rules', 'reset_rules', 'stop_pose')
NAME_RE = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9 _-]{0,39}')

BASE, SHOULDER, ELBOW, TILT, SPINNER = range(5)
DEFAULT_RULES = {
    'unfold_order': HOME_ORDER[::-1],  # tilt, elbow, base, shoulder, spinner
    'direct_joints': [BASE],           # if only these differ, skip folding (a scan)
    'speed': HOME_MAX_SPEED,
    'scan_angle': 30.0,                # degrees of base either side of the pose
}
MIN_SCAN_DEG = 5.0

SAME_POSE_DEG = 2.0    # a joint this close to the pose counts as already there when routing
ANNOUNCE_S = 1.0       # between saying "Moving" and moving, for hands to get clear
ANNOUNCED_FOR_S = 5.0  # a client that finished a move this recently isn't announced again
STALL_S = 2.0          # the moving joint must turn STALL_DEG in this long, or it's pushing on something
STALL_DEG = 0.5
KEEP_RESULTS = 8       # clients whose last move is remembered


def _number(x, lo, hi):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and lo <= x <= hi


def rules_error(rules):
    """Why these rules can't be used, or None."""
    if not isinstance(rules, dict) or set(rules) != set(DEFAULT_RULES):
        return f"rules are {', '.join(DEFAULT_RULES)}"
    order, direct = rules['unfold_order'], rules['direct_joints']
    if not isinstance(order, list) or any(type(j) is not int for j in order) or sorted(order) != list(range(5)):
        return "the unfold order needs every joint once"
    if order.index(SPINNER) < max(order.index(TILT), order.index(ELBOW)):
        return "Wrist rotate must come after Elbow and Wrist tilt: it can't turn until both are clear"
    if not isinstance(direct, list) or any(type(j) is not int or j not in range(SPINNER) for j in direct) \
            or len(set(direct)) != len(direct):
        return "only Base, Shoulder, Elbow and Wrist tilt can move directly"
    if not _number(rules['speed'], HOME_MIN_SPEED, HOME_MAX_SPEED):
        return f"speed is {HOME_MIN_SPEED} to {HOME_MAX_SPEED}"
    if not _number(rules['scan_angle'], MIN_SCAN_DEG, MAX_BASE_OFFSET_DEG):
        return f"scan angle is {MIN_SCAN_DEG:.0f} to {MAX_BASE_OFFSET_DEG:.0f} degrees"
    return None


def pose_error(calibration, angles):
    """Why the arm can't go to these five angles, or None."""
    for j, name in enumerate(JOINT_NAMES):
        cal = calibration.get(j)
        if cal is None:
            return f"{name} isn't calibrated"
        if math.isnan(angles[j]):
            return f"{name} has no encoder reading"
        if not cal['min_limit'] + LIMIT_MARGIN_DEG <= angles[j] <= cal['max_limit'] - LIMIT_MARGIN_DEG:
            return f"{name} at {angles[j]:.0f} deg is outside its limits"
    if abs(angles[SPINNER] - calibration[SPINNER]['home']) > SAME_POSE_DEG:
        tilt_clear = calibration[TILT]['home'] + TILT_SPINNER_CLEARANCE_DEG
        if angles[ELBOW] < ELBOW_SPINNER_CLEARANCE_DEG or angles[TILT] < tilt_clear:
            return (f"Wrist rotate can't turn there: it needs Elbow at {ELBOW_SPINNER_CLEARANCE_DEG:.0f} deg "
                    f"or more and Wrist tilt at {tilt_clear:.0f} or more")
    return None


class PoseStore:
    """The poses and rules in poses.json."""

    def __init__(self, path=POSES_FILE):
        self.path = path
        self.poses = {}
        self.rules = dict(DEFAULT_RULES)
        if not os.path.exists(path):
            return
        try:
            with open(path) as f:
                saved = json.load(f)
            poses = {str(n): [float(a) for a in angles] for n, angles in saved['poses'].items()}
            error = rules_error(saved['rules'])
            if error or any(len(a) != 5 or not all(map(math.isfinite, a)) for a in poses.values()):
                raise ValueError(error or "a pose isn't five angles")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            print(f"POSES: can't use {path} ({e}): no poses, default rules. Kept as {path}.bad")
            os.replace(path, path + '.bad')
            return
        self.poses, self.rules = poses, saved['rules']

    def write(self, poses=None, rules=None):
        """Save to disk first, then use: a failed write changes nothing."""
        poses = self.poses if poses is None else poses
        rules = self.rules if rules is None else rules
        with open(self.path + '.tmp', 'w') as f:
            json.dump({'poses': poses, 'rules': rules}, f, indent=2)
        os.replace(self.path + '.tmp', self.path)
        self.poses, self.rules = poses, rules


class PoseMover:

    def __init__(self, arm, store, say=print, clock=time.monotonic):
        self.arm = arm
        self.store = store
        self._say = say
        self.clock = clock
        self.results = {}    # client -> its newest move, newest client last
        self._move = None    # the move in progress: one of the results
        self._finished = {}  # client -> when its last move ended
        self._stop_asked = False  # stop_pose: the next step() ends the move, and main.py stops the motors

    @property
    def active(self):
        return self._move is not None

    @property
    def client(self):
        return self._move['client'] if self._move else None

    # ---- saving poses and rules (dashboard commands) ------------------------------------------
    def command(self, cmd):
        """Run one of COMMANDS; {'ok': True} or {'ok': False, 'error': ...}."""
        error = getattr(self, '_' + cmd['cmd'])(cmd)
        return {'ok': True} if error is None else {'ok': False, 'error': error}

    def _stop_pose(self, cmd):
        """End the move in progress at the next step. Nothing to stop is fine."""
        self._stop_asked = self.active
        return None

    def _save_pose(self, cmd):
        name = cmd.get('name')
        if not isinstance(name, str) or not NAME_RE.fullmatch(name.strip()):
            return "a pose name is 1-40 letters, digits, spaces, - or _"
        name = name.strip()
        if self.active:
            return "the arm is moving: wait for it to stop"
        if name in self.store.poses and cmd.get('replace') is not True:
            return f"{name!r} already exists"
        angles = self.arm.joint_pos()
        error = pose_error(self.arm.calibration, angles)
        if error is None:
            self.store.write(poses={**self.store.poses, name: [round(a, 1) for a in angles]})
            print(f"POSES: saved {name!r} {self.store.poses[name]}")
        return error

    def _delete_pose(self, cmd):
        name = cmd.get('name')
        if not isinstance(name, str) or name not in self.store.poses:
            return f"no pose named {name!r}"
        self.store.write(poses={n: a for n, a in self.store.poses.items() if n != name})
        return None

    def _set_rules(self, cmd):
        changes = cmd.get('rules')
        if not isinstance(changes, dict):
            return "rules must be an object"
        rules = {**self.store.rules, **changes}
        error = rules_error(rules)
        if error is None:
            self.store.write(rules=rules)
        return error

    def _reset_rules(self, cmd):
        self.store.write(rules=dict(DEFAULT_RULES))
        return None

    # ---- moving ------------------------------------------------------------------------------
    def start(self, msg, busy=None):
        """A client's pose message. busy: why the arm can't be moved now, or None.
        The answer, refusals included, is in results under the client's name and seq."""
        client, name = msg['client'], msg['name']
        if busy is None and self.active and self.client != client:
            busy = f"the arm is already moving for {self.client}"
        if busy is None and self.active:
            self.stop("replaced by a new move")
        result = {'client': client, 'seq': msg['seq'], 'name': name, 'status': 'moving', 'reason': None}
        self._stop_asked = False
        self.results.pop(client, None)
        self.results[client] = result
        while len(self.results) > KEEP_RESULTS:
            oldest = next(iter(self.results))
            self.results.pop(oldest)
            self._finished.pop(oldest, None)

        error, target = busy, None
        if error is None and name not in self.store.poses:
            error = f"no pose named {name!r}. Saved: {', '.join(sorted(self.store.poses)) or 'none'}"
        pos = self.arm.joint_pos()
        if error is None:
            target = list(self.store.poses[name])
            target[BASE] += msg.get('base_offset', 0.0)
            # where it is must be readable, where it's going must be reachable
            error = next((f"{JOINT_NAMES[j]} has no encoder reading or zero"
                          for j in range(5) if math.isnan(pos[j])), None) \
                or pose_error(self.arm.calibration, target)
        if error is not None:
            result.update(status='failed', reason=error)
            print(f"POSE: {client} asked for {name!r}, refused: {error}")
            return

        rules = self.store.rules
        self._move = result
        self._target = target
        self._speed = rules['speed']
        direct = [j for j in rules['unfold_order'] if j in rules['direct_joints']]
        self._folding = any(abs(target[j] - pos[j]) > SAME_POSE_DEG for j in range(5) if j not in direct)
        self._joints = rules['unfold_order'] if self._folding else direct
        self._progress = None  # (joint, its angle, when): the last time the moving joint got anywhere
        now = self.clock()
        self._starts_at = now
        if not self._folding and self._unfold_action(pos) is None:
            self._end('done')
            return
        print(f"POSE: going to {name!r} for {client}, {'folding first' if self._folding else 'directly'}")
        if now - self._finished.get(client, -math.inf) > ANNOUNCED_FOR_S:
            self._say(MOVING)
            self._starts_at = now + ANNOUNCE_S

    def step(self, alive):
        """The next action, or None while waiting to start and once the move has ended.
        alive: whether the client that asked is still there."""
        if not alive:
            return self.stop("the client that asked went quiet")
        if self._stop_asked:
            return self.stop("stopped from the station")
        now = self.clock()
        if now < self._starts_at:
            return None
        pos = self.arm.joint_pos()
        for j, p in enumerate(pos):
            if math.isnan(p):
                return self.stop(f"lost the {JOINT_NAMES[j]} encoder")
        action = None
        if self._folding:
            action = self.arm._joint_home_action()
            self._folding = action is not None
        if action is None:
            action = self._unfold_action(pos)
        if action is None:
            return self._end('done')

        moving = int(abs(action[:5]).argmax())
        if self._progress is None or self._progress[0] != moving \
                or abs(pos[moving] - self._progress[1]) >= STALL_DEG:
            self._progress = (moving, pos[moving], now)
        elif now - self._progress[2] > STALL_S:
            return self.stop(f"{JOINT_NAMES[moving]} stopped turning at {pos[moving]:.0f} deg: is it blocked?")
        return action

    def _unfold_action(self, pos):
        for j in self._joints:
            err = self._target[j] - pos[j]
            if abs(err) > HOME_TOLERANCE_DEG:
                return self.arm._move_toward_home(j, err, self._speed)
        return None

    def stop(self, reason):
        """End the move short of the pose. The caller stops the motors."""
        return self._end('failed', reason)

    def _end(self, status, reason=None):
        self._move.update(status=status, reason=reason)
        print(f"POSE: {self._move['name']!r} {status}" + (f": {reason}" if reason else ''))
        self._finished[self.client] = self.clock()
        self._move = None
        self._stop_asked = False

    def state(self):
        """What clients and the page see, merged into main.py's state message."""
        return {'poses': self.store.poses, 'pose_rules': self.store.rules,
                'pose_moves': list(self.results.values())}


def busy_reason(client, homing, calibrating, phase, driver):
    """Why a pose move for client can't start now, or None. driver: who is driving the arm."""
    if homing:
        return "the arm is homing"
    if calibrating:
        return "a joint is being calibrated"
    if phase != 'idle':
        return "a demo is in progress"
    if driver is not None and driver != client:
        return f"{driver} is driving the arm"
    return None


def interruption(pad_action, homing, calibrating, phase, client_action):
    """Why a move in progress must stop now, or None."""
    if pad_action is not None:
        return "the robot's pad was moved"
    if homing:
        return "homing was asked for"
    if calibrating:
        return "a calibration started"
    if phase != 'idle':
        return "a demo started"
    if client_action is not None and client_action.any():
        return "something else started driving the arm"
    return None

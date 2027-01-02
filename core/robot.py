import collections
import json
import math
import os
import serial
from serial.tools import list_ports
import subprocess
import time
import numpy as np

from core.gripper import Gripper

CALIBRATION_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'calibration.json')
ENCODER_COUNTS = 4096
JOINT_NAMES = ['Base', 'Shoulder', 'Elbow', 'Wrist tilt', 'Wrist rotate']

# Raw encoder counts -> degrees, chosen so forward of vertical is positive.
# Shoulder: raw reading rises as the arm goes back, so -1 (calibration, 2026-10-19).
# Elbow: zero is its rest pose, positive runs from rest toward the far end, +1 (2026-11-30).
ANGLE_SIGN = [1, -1, 1, 1, 1]

# +1 if a positive action increases that joint's angle. Shoulder: positive action
# raises the raw reading (encoder_check.py), i.e. moves the arm back, so -1.
# Elbow: positive action moves the forearm up/back (2026-10-27), which lowers the
# angle under the old -1 sign and raises it under the new +1, so +1 (2026-11-30).
# Tilt: +1, confirmed by tools/go_home (2026-11-30).
# Base: -1. A positive action turns it right, which lowers the angle (left is positive).
# With +1, homing ran it left past 137 deg and the limit blocked the way back (2026-12-06).
ACTION_SIGN = [-1, -1, 1, 1, 1]

# Fixed range per joint in degrees from its zero: (min_limit, max_limit, home).
# Calibration only sets each joint's zero; limits and home come from here.
# Home is the pose that sits well with gravity when power is off.
JOINT_RANGES = {
    0: (-90.0, 90.0, 0.0),      # base: 0 = arm straight
    1: (-52.3, 102.7, -22.9),   # shoulder: 0 = vertical
    2: (-4.0, 137.4, 0.0),      # elbow: 0 = at rest (was -5.8; went too far down, 2026-12-13)
    3: (-90.0, 90.0, -51.9),    # tilt: 0 = straight, no tilt
    4: (-90.0, 90.0, 0.0),      # spinner: 0 = straight
}

# Back homes one joint at a time in this order, to avoid running into things:
# spinner, shoulder, base, elbow, tilt. Before the spinner: shoulder back to 20 deg,
# tilt and elbow clear of it (below).
HOME_ORDER = [4, 1, 0, 2, 3]
# With the elbow at rest the spinner can't turn (Robert 2026-12-07), so before homing the
# spinner the elbow moves out to this; it comes back to rest later in HOME_ORDER. Tilt at or
# past its home toward -90 pins it too, so first tilt straightens to this far past home.
ELBOW_SPINNER_CLEARANCE_DEG = 10.0
TILT_SPINNER_CLEARANCE_DEG = 10.0
# A failed grasp can leave the gripper pressed on the table, pinning the spinner (Robert
# 2026-12-14): before anything else, a shoulder leaning forward past this comes back to it.
SHOULDER_SPINNER_CLEARANCE_DEG = 20.0

HOME_TOLERANCE_DEG = 1.0
HOMING_GAP_S = 0.5       # no homing step for this long: the next one starts a new homing
SPINNER_SETTLE_S = 0.3   # a corrected spinner must read home this long (its reading lags ~0.2 s)
HOME_SLOW_DEG = 10.0     # start slowing down this far from home
HOME_MIN_SPEED = 0.15    # normalized action, ~5 deg/s on the shoulder
HOME_MAX_SPEED = 0.5     # ~8 deg/s on the shoulder

# Soft limits. The encoder reaches us up to ~200ms late, so slow down well
# before a limit and stop a little short of it.
LIMIT_SLOW_DEG = [10.0, 10.0, 10.0, 10.0, None]  # per joint: cap speed toward a limit within this
# The spinner brakes by distance instead (Robert 2026-12-01: getting to 90 fast is a win).
# Its encoder reading is up to ENCODER_LATENCY_S old, so it first estimates where it
# really is from what it was told to do since (modelling the firmware's ramp), then
# goes no faster than it can stop in the room left at the firmware's deceleration.
ENCODER_LATENCY_S = 0.2
STEPS_PER_DEG = {4: 3200 / 360}
MAX_STEP_RATE = {4: 1200}  # firmware cap, steps/s (E1_MAX_RATE)
ACCEL_DEG_S2 = {4: 4000 / (3200 / 360)}  # firmware E1_ACCEL 4000 steps/s^2, ~450 deg/s^2
GRIPPER_OPEN = -1  # gripper step direction that opens it
GRIPPER_SCAN_S = 1.0  # how often to look for an unplugged gripper
GRIPPER_DROP_S = 1.0  # silent this long = unplugged; shorter dropouts recover in place
GRIPPER_HOME_STALL_LOOPS = 10  # homing stops waiting on a gripper whose goal hasn't moved this many loops
LIMIT_SLOW_SPEED = 0.15  # ~5 deg/s on the shoulder, ~1 deg of overshoot
LIMIT_MARGIN_DEG = 1.0   # block motion toward a limit this far short of it

# Step delay (us) at the smallest action, per joint; full stick is 200 us for all.
# The spinner is 3200 steps/rev, so 1800 us would be ~63 deg/s, too fast for homing
# and the limit slow zone. 30000 us with a geometric curve gives ~5 deg/s at 0.15
# (HOME_MIN_SPEED) and still reaches the firmware's 1200 steps/s cap near 3/4 stick.
SLOWEST_DELAY_US = [1800, 1800, 1800, 1800, 30000]
FASTEST_DELAY_US = 200



def _derive(joint, zero_raw):
    """A joint's calibration entry: its zero plus the fixed range and home."""
    lo, hi, home = JOINT_RANGES[joint]
    return {'zero_raw': zero_raw, 'min_limit': lo, 'max_limit': hi, 'home': home}


def step_delays_us(magnitudes):
    """Step delay per motor for action magnitudes 0..1 (smaller = faster).

    Magnitude 0.1..1.0 maps to slowest..fastest; t=0 at 0.1, t=1 at 1.0.
    """
    t = np.clip((np.asarray(magnitudes, dtype=float) - 0.1) / 0.9, 0, 1)
    slowest = np.array(SLOWEST_DELAY_US, dtype=float)
    linear = slowest - t * (slowest - FASTEST_DELAY_US)
    # A long slowest delay needs a geometric curve, or most of the stick is a crawl
    geometric = slowest * (FASTEST_DELAY_US / slowest) ** t
    return np.where(slowest > 1800, geometric, linear)


def joint_speed_deg_s(j, magnitude):
    """How fast joint j turns at this action magnitude (joints in STEPS_PER_DEG only)."""
    if magnitude == 0:
        return 0.0
    mags = np.zeros(5)
    mags[j] = abs(magnitude)
    rate = min(1e6 / step_delays_us(mags)[j], MAX_STEP_RATE[j])
    return rate / STEPS_PER_DEG[j]


def brake_magnitude(j, room_deg):
    """Largest action magnitude at which joint j can still stop within room_deg
    (its estimated real distance to the limit) at the firmware's deceleration."""
    allowed = math.sqrt(2 * ACCEL_DEG_S2[j] * max(room_deg - LIMIT_MARGIN_DEG, 0))
    if joint_speed_deg_s(j, 1.0) <= allowed:
        return 1.0
    lo, hi = 0.1, 1.0  # below 0.1 it creeps at the slowest speed anyway
    for _ in range(20):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if joint_speed_deg_s(j, mid) <= allowed else (lo, mid)
    return lo


def slow_zone_deg(j):
    """How far from a limit joint j starts slowing (for the dashboard)."""
    if LIMIT_SLOW_DEG[j] is not None:
        return LIMIT_SLOW_DEG[j]
    v = joint_speed_deg_s(j, 1.0)
    return v * ENCODER_LATENCY_S + v * v / (2 * ACCEL_DEG_S2[j]) + LIMIT_MARGIN_DEG


class Arm():
    states_read = 0  # STATE lines with encoders so far, so a watcher can tell a new one
    home_error = None  # why the last home_action() gave up short of home, None if it didn't

    def __init__(self, serial_interface=None) -> None:
        # Controls -
        # action [base, shoulder]
        # base - positive = right, negative = left
        # shoulder - positive = back, negative = forward (confirmed by encoder, 2026-10-19)

        if serial_interface is None:
            serial_interface = self.get_arduino_port()

        if serial_interface is None:
            raise RuntimeError("No Arduino port found")

        # Clear HUPCL at OS level so DTR is not dropped on open or close.
        # DTR going LOW is what pulses RESET on the Arduino — this prevents that.
        subprocess.run(['stty', '-F', serial_interface, '-hupcl'], capture_output=True)

        self.server = serial.Serial(serial_interface, 115200, timeout=0.01)
        time.sleep(0.1)

        # Clear any startup messages
        self.server.reset_input_buffer()

        # XR3230 bus servo on its own USB board; None if it isn't plugged in.
        # Hot-pluggable: _read_gripper scans for it while it's missing.
        self._mega_port = serial_interface
        self._gripper_scan = Gripper.connect
        self.gripper = Gripper.connect(exclude=serial_interface)

        # Position tracking (from step counts + servo angle)
        self.position = [0, 0, 0, 0, 0, 90]

        # Raw AS5600 angle per joint, 0-4095; -1 = no sensor, no magnet, or read error
        self.encoders = [-1, -1, -1, -1, -1]

        # {joint: {'zero_raw', 'home', 'min_limit', 'max_limit'}}, angles in degrees;
        # only zero_raw is saved, the rest comes from JOINT_RANGES
        self.calibration = self.load_calibration()

        # The joint being calibrated jogs without soft limits; the rest stay limited
        self.unlimited_joint = None
        self._limited = set()  # joints currently held by a limit, for logging changes

    def step(self, action):
        """
        Send velocity command. Motors continue at this velocity until next command.

        Args:
            action: [x_speed, y_speed, z_speed, e0_speed, e1_speed, servo_step]
                    Motor speeds are delay in µs (sign = direction, smaller = faster, 0 = stopped)
                    servo_step is discrete: -1 (open), 0, or +1 (close)

        Returns:
            observation: current position [x, y, z, e0, e1, gripper_ticks]
        """

        action = np.array(action, dtype=float)
        action = self._apply_limits(action)
        self.last_action = action.copy()  # what the arm really got, for the dashboard
        self._track_motion(action)

        motor_action = action[:5]
        servo_step = int(np.sign(action[5]))  # -1, 0 or +1 whatever the magnitude

        signs = np.sign(motor_action)
        magnitudes = np.abs(motor_action)
        delays = step_delays_us(magnitudes)

        delays[3] = int(delays[3] * 0.5)

        # Where magnitude is 0 (deadzone), set delay to 0 (no movement)
        delays = np.where(magnitudes == 0, 0, delays)

        action_scaled = signs * delays

        if self.gripper:
            self.gripper.step(servo_step)

        # Build and send command. The 6th field was the Mega's PWM servo;
        # the gripper is a bus servo now, so it's always 0.
        move_string = "MOVE"
        for val in action_scaled:
            move_string += " " + str(int(val))
        move_string += " 0"
        move_string += "\n"

        print(move_string)

        self.server.write(move_string.encode())
        self._read_state()
        self._read_gripper()

        return self.position

    def _read_gripper(self):
        self._hot_plug_gripper()
        if self.gripper:
            self.position[5] = self.gripper.position()

    def _hot_plug_gripper(self):
        """Drop a gripper that has been silent GRIPPER_DROP_S (its board was unplugged and the
        port is dead), and look for one at most every GRIPPER_SCAN_S while there's none."""
        scan = getattr(self, '_gripper_scan', None)
        if scan is None:
            return  # built without __init__ (tests): no hot-plug
        now = getattr(self, 'clock', time.monotonic)()
        g = self.gripper
        if g is not None:
            if not getattr(g, '_lost', False):
                self._gripper_lost_at = None
            elif getattr(self, '_gripper_lost_at', None) is None:
                self._gripper_lost_at = now
            elif now - self._gripper_lost_at >= GRIPPER_DROP_S:
                print("Gripper gone - looking for it again")
                g.close()
                self.gripper = None
                self._gripper_lost_at = None
                self._gripper_scan_at = now + GRIPPER_SCAN_S
            return
        if now >= getattr(self, '_gripper_scan_at', 0.0):
            self._gripper_scan_at = now + GRIPPER_SCAN_S
            self.gripper = scan(self._mega_port, quiet=True)

    def _read_state(self):
        """Read and parse any available state updates from the robot."""
        while self.server.in_waiting > 0:
            try:
                response = self.server.readline().decode().strip()
                if response.startswith("STATE"):
                    parts = response.split()
                    if len(parts) >= 7:
                        # parts[6] is the Mega's old PWM servo, always 90: the gripper's own
                        # reading stays (it was published as the gripper now and then)
                        self.position = [*(int(p) for p in parts[1:6]), self.position[5]]
                    if len(parts) >= 12:
                        self.encoders = [int(p) for p in parts[7:12]]
                        self.states_read += 1
            except:
                pass  # Ignore decode errors

    def stop(self):
        """Stop all motors."""
        self.server.write(b"STOP 0 0 0 0 0 0\n")
        return self.position

    def home_gripper(self):
        """Stop the joints, then home the gripper. True on success."""
        self.stop()
        return self.gripper.home()

    def get_position(self):
        """Get latest position without sending a command."""
        self._read_state()
        self._read_gripper()
        return self.position

    def reset_position(self):
        """Reset position tracking to zero."""
        self.position = [0, 0, 0, 0, 0, 90]

    @staticmethod
    def raw_to_deg(joint, raw, zero_raw):
        """Degrees from zero, wrapped to [-180, 180)."""
        counts = (raw - zero_raw + ENCODER_COUNTS // 2) % ENCODER_COUNTS - ENCODER_COUNTS // 2
        return ANGLE_SIGN[joint] * counts * 360.0 / ENCODER_COUNTS

    def joint_pos(self):
        """Joint angles in degrees from vertical; NaN where a joint is uncalibrated or has no reading."""
        self._read_state()
        pos = [math.nan] * 5
        for j, cal in self.calibration.items():
            if self.encoders[j] >= 0:
                pos[j] = self.raw_to_deg(j, self.encoders[j], cal['zero_raw'])
        return pos

    def ready_to_home(self):
        """True once every joint with a home has an encoder reading (none before the Mega's
        first STATE after a reset), and there is at least one such joint."""
        pos = self.joint_pos()
        homed = [j for j, cal in self.calibration.items() if 'home' in cal]
        return bool(homed) and not any(math.isnan(pos[j]) for j in homed)

    def home_action(self):
        """Action that moves one joint toward home and opens the gripper, or None once done
        or given up: then home_error says why.

        Joints go one at a time in HOME_ORDER; joints without a home are skipped.
        The gripper opens alongside (it can't hit anything by opening).
        """
        action = self._joint_home_action()
        grip = self._gripper_home_step()
        if action is None and grip == 0:
            return None
        if action is None:
            action = np.zeros(6)
        action[5] = grip
        return action

    def _gripper_home_step(self):
        """GRIPPER_OPEN until the gripper's goal is at its open limit; 0 if done, not homed,
        lost, or stuck (goal unchanged for GRIPPER_HOME_STALL_LOOPS, e.g. no 12 V)."""
        g = self.gripper
        if g is None or g.limits is None or g.goal == g.limits[0] or getattr(g, '_lost', False):
            return 0
        now = getattr(self, 'clock', time.monotonic)()
        last = getattr(self, '_grip_home', None)
        if last is None or now - last['at'] > 1.0 or last['goal'] != g.goal:
            last = {'goal': g.goal, 'stalled': 0}  # new homing, or it moved
        else:
            last['stalled'] += 1
        last['at'] = now
        self._grip_home = last
        if last['stalled'] >= GRIPPER_HOME_STALL_LOOPS:
            if last['stalled'] == GRIPPER_HOME_STALL_LOOPS:
                print("HOME: gripper isn't opening (no 12 V? blocked?) - not waiting for it")
            return 0
        return GRIPPER_OPEN

    def _joint_home_action(self):
        self.home_error = None
        homed = {j: cal for j, cal in self.calibration.items() if 'home' in cal}
        if not homed:
            self.home_error = "no joint has a saved zero"
            return None

        pos = self.joint_pos()
        for j in homed:
            if math.isnan(pos[j]):
                self.home_error = f"no encoder reading on {JOINT_NAMES[j]}"
                return None

        # The spinner is corrected once per homing: finish it, then move on and never go back
        # to it, even if it gets knocked (Robert 2026-12-31). A reading flickering across the
        # tolerance used to make the elbow lift and lower for minutes. Home at the start is
        # done at once; after a correction it has to stay home for SPINNER_SETTLE_S.
        now = getattr(self, 'clock', time.monotonic)()
        if now - getattr(self, '_homing_at', -math.inf) > HOMING_GAP_S:
            self._spinner_done, self._spinner_home_since = False, -math.inf
        self._homing_at = now
        spinner_off = False
        if 4 in homed and not self._spinner_done:
            spinner_off = abs(homed[4]['home'] - pos[4]) > HOME_TOLERANCE_DEG
            if spinner_off:
                self._spinner_home_since = None
            elif self._spinner_home_since is None:
                self._spinner_home_since = now
            if not spinner_off:
                if now - self._spinner_home_since < SPINNER_SETTLE_S:
                    return np.zeros(6)  # hold still until the reading has caught up
                self._spinner_done = True
        if spinner_off and 1 in homed and pos[1] > SHOULDER_SPINNER_CLEARANCE_DEG:
            # Back, lifting the gripper off the table; shoulder goes on home later in HOME_ORDER
            return self._move_toward_home(1, SHOULDER_SPINNER_CLEARANCE_DEG - pos[1])
        tilt_clear = homed[3]['home'] + TILT_SPINNER_CLEARANCE_DEG if 3 in homed else None
        if spinner_off and tilt_clear is not None and pos[3] < tilt_clear:
            # Tilt at home or toward -90 pins the spinner too (Robert 2026-12-07): straighten
            # it 10 deg past home first. Straightening only loosens the wrist, so it's safe
            # with the spinner off home; tilt comes back to home last in HOME_ORDER.
            return self._move_toward_home(3, tilt_clear - pos[3])
        if spinner_off and 2 in homed and pos[2] < ELBOW_SPINNER_CLEARANCE_DEG:
            # Slowly; lifting only ever moves it out, so jitter at the line can't oscillate
            action = np.zeros(6)
            action[2] = ACTION_SIGN[2] * HOME_MIN_SPEED
            return action

        for j in HOME_ORDER:
            if j not in homed or (j == 4 and self._spinner_done):
                continue
            err = homed[j]['home'] - pos[j]
            if abs(err) <= HOME_TOLERANCE_DEG:
                continue
            return self._move_toward_home(j, err)
        return None

    def _move_toward_home(self, j, err, max_speed=HOME_MAX_SPEED):
        """Action driving joint j by err degrees toward home (or a pose: core/poses.py), slowing
        over the last HOME_SLOW_DEG."""
        speed = HOME_MIN_SPEED + (max_speed - HOME_MIN_SPEED) * min(abs(err) / HOME_SLOW_DEG, 1.0)
        action = np.zeros(6)
        action[j] = ACTION_SIGN[j] * np.sign(err) * speed
        return action

    def _track_motion(self, action):
        """Model how fast each braking joint is really turning (the firmware ramps toward
        the commanded speed) and remember it for ENCODER_LATENCY_S."""
        now = getattr(self, 'clock', time.monotonic)()
        if not hasattr(self, '_motion'):
            self._motion = {j: {'v': 0.0, 'at': now, 'history': collections.deque()} for j in STEPS_PER_DEG}
        for j, m in self._motion.items():
            target = ACTION_SIGN[j] * np.sign(action[j]) * joint_speed_deg_s(j, abs(action[j]))
            dv = ACCEL_DEG_S2[j] * (now - m['at'])
            m['v'] = min(m['v'] + dv, target) if target > m['v'] else max(m['v'] - dv, target)
            m['at'] = now
            m['history'].append((now, m['v']))
            while m['history'] and m['history'][0][0] < now - ENCODER_LATENCY_S - 0.1:
                m['history'].popleft()

    def _travel_since_reading(self, j):
        """Degrees joint j has (by the model) turned during the encoder's latency."""
        motion = getattr(self, '_motion', {}).get(j)
        if not motion or not motion['history']:
            return 0.0
        now = getattr(self, 'clock', time.monotonic)()
        start = now - ENCODER_LATENCY_S
        points = list(motion['history'])
        travel = 0.0
        for (t0, v), (t1, _) in zip(points, points[1:] + [(now, None)]):
            lo, hi = max(t0, start), min(t1, now)
            if hi > lo:
                travel += v * (hi - lo)
        return travel

    def _apply_limits(self, action):
        """Slow, then block, motion toward a joint's calibrated limits; block it entirely with no reading."""
        pos = self.joint_pos()
        limited = set()
        u = self.unlimited_joint
        if u is not None and self.encoders[u] < 0 and action[u] != 0:
            action[u] = 0  # calibrating, but can't see it: don't move it blind
            limited.add(u)
        for j, cal in self.calibration.items():
            if 'max_limit' not in cal or action[j] == 0 or j == self.unlimited_joint:
                continue
            if math.isnan(pos[j]):
                action[j] = 0  # no reading: don't move a joint we can't see
                limited.add(j)
                continue
            # Which way the angle will move, and how far until the limit that way
            moving = ACTION_SIGN[j] * np.sign(action[j])
            room = cal['max_limit'] - pos[j] if moving > 0 else pos[j] - cal['min_limit']
            if room <= LIMIT_MARGIN_DEG:
                action[j] = 0
                limited.add(j)
            elif LIMIT_SLOW_DEG[j] is None:
                room_now = room - moving * self._travel_since_reading(j)  # where it really is
                if room_now <= LIMIT_MARGIN_DEG:
                    action[j] = 0
                    limited.add(j)
                else:
                    action[j] = np.sign(action[j]) * min(abs(action[j]), brake_magnitude(j, room_now))
            elif room <= LIMIT_SLOW_DEG[j]:
                action[j] = np.sign(action[j]) * min(abs(action[j]), LIMIT_SLOW_SPEED)

        if limited != self._limited:
            print(f"LIMIT: holding joints {sorted(limited)} pos={pos}")
            self._limited = limited
        return action

    @staticmethod
    def load_calibration():
        """{joint: {'zero_raw', 'min_limit', 'max_limit', 'home'}} for each joint with a saved zero."""
        if not os.path.exists(CALIBRATION_FILE):
            return {}
        with open(CALIBRATION_FILE) as f:
            saved = {int(j): cal for j, cal in json.load(f).items()}
        calibration = {}
        for j, cal in saved.items():
            if j == 2 and 'home' in cal:
                # Old format: the elbow's zero was vertical, under the old -1 sign.
                # Under the new sign its limits and home would be ~60 deg off.
                print("CALIBRATION: elbow entry is the old format - ignoring it, recalibrate the elbow")
                continue
            calibration[j] = _derive(j, cal['zero_raw'])
        return calibration

    def save_calibration(self, captured):
        """Merge captured zeros into the calibration; the file stores only zeros."""
        for j, cal in captured.items():
            self.calibration[j] = _derive(j, cal['zero_raw'])
        with open(CALIBRATION_FILE, 'w') as f:
            json.dump({str(j): {'zero_raw': cal['zero_raw']}
                       for j, cal in sorted(self.calibration.items())},
                      f, indent=2)

    @staticmethod
    def get_arduino_port():
        """Returns the Arduino port or None.

        Genuine Arduino boards win over generic USB-serial chips: the gripper
        servo's bus board is a CH340 too, and must not be mistaken for the Mega.
        """
        ports = list_ports.comports()
        genuine = [p.device for p in ports
                   if p.vid == 0x2341 or 'Arduino' in (p.description or '')]
        if genuine:
            return genuine[0]
        generic = [p.device for p in ports if p.vid in [0x1A86, 0x0403]]  # CH340, FTDI clones
        return generic[0] if generic else None

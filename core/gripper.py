"""XR3230 gripper: a Feetech STS bus servo on a CH340 USB debug board.

Hold-to-move: each step nudges the goal position toward open or closed,
inside limits found by homing (Start). No homed limits, no movement.
The torque cap stays on, so closing on something stalls at that force
instead of crushing it. Needs 12V on the board's barrel jack; on USB
power alone the servo answers but can't move.
"""
import json
import os
import termios
import time

import serial
from serial.tools import list_ports

SERVO_ID = 1
BAUD = 1_000_000

TORQUE_LIMIT = 300    # of 1000; moved cleanly at 30% in testing (2026-11-26)
TICKS_PER_STEP = 30   # ~130 deg/s at the 50 Hz control loop (3x the first try, 2026-11-26)
GOAL_SPEED = 3000     # ticks/s, faster than the 1500 ticks/s stepping rate
ACCELERATION = 150    # x100 ticks/s^2; reaches full speed in ~0.1s
# How far the goal may run ahead of where the servo actually is. Closed on
# something, the servo stops; without this the goal keeps walking toward
# the closed limit, the servo stalls hard, and opening has to unwind it first.
MAX_LEAD_TICKS = 200

# Closing turns the horn toward lower ticks (flipped on the bench, 2026-11-26)
CLOSE_SIGN = -1

# Homed limits, {"open": ticks, "closed": ticks}. Missing = locked.
LIMITS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'gripper.json')
LOCKED = "Gripper locked: no homed limits - press Start to home it"

# Homing: stall gently into each hard stop in wheel mode (2026-11-29)
HOME_TORQUE = 150     # of 1000, so hitting a stop is soft
HOME_SPEED = 300      # ticks/s, ~26 deg/s
HOME_MARGIN = 50      # limits sit this far (~4 deg) inside each stop
MIN_STROKE = 200      # shorter than this is a jam, not a gripper
STALL_SPEED = 20      # ticks/s; below this counts as stopped
STALL_TIME = 0.15     # s stopped before it's a stall
HOME_POLL = 0.02

PING, READ, WRITE = 0x01, 0x02, 0x03
REG_MIN_ANGLE = 9       # EEPROM; the servo refuses goals outside these
REG_MAX_ANGLE = 11
REG_MODE = 33           # 0 position, 1 wheel
REG_TORQUE_ENABLE = 40
REG_ACCELERATION = 41
REG_GOAL_POSITION = 42
REG_GOAL_SPEED = 46
REG_TORQUE_LIMIT = 48
REG_LOCK = 55           # 0 unlocks EEPROM writes
REG_PRESENT_POSITION = 56  # followed by present speed (58)


class HomingError(Exception):
    pass


def packet(servo_id, instr, params=b''):
    body = bytes([servo_id, len(params) + 2, instr]) + bytes(params)
    return b'\xff\xff' + body + bytes([~sum(body) & 0xFF])


def load_limits(path):
    """(open_ticks, closed_ticks), or None if there are no usable homed limits."""
    try:
        with open(path) as f:
            d = json.load(f)
        return int(d['open']), int(d['closed'])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_limits(path, open_ticks, closed_ticks):
    with open(path, 'w') as f:
        json.dump({'open': open_ticks, 'closed': closed_ticks}, f)


def clear_limits(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def find_gripper_port(exclude):
    """First CH340 that isn't the Mega's port."""
    for p in list_ports.comports():
        if p.vid == 0x1A86 and p.device != exclude:
            return p.device
    return None


class Gripper:

    def __init__(self, ser, limits_file=None):
        self.ser = ser
        self._lost = False
        self.limits_file = limits_file or LIMITS_FILE
        self.limits = load_limits(self.limits_file)
        self._said_locked = False
        if self.limits is None:
            self._locked_notice()
        pos = self._read_position()
        if pos is None:
            raise RuntimeError("gripper servo didn't report its position")
        self._setup(pos)

    def _setup(self, pos):
        """Cap, speed, and hold at pos. These are RAM registers: a servo reset
        brings torque back up from EEPROM (1000), so redo this after any dropout."""
        self._position = pos
        self.goal = pos
        self._write(REG_TORQUE_ENABLE, 0, 1)  # mode only changes with torque off
        self._write(REG_MODE, 0, 1)           # position mode
        self._write(REG_TORQUE_LIMIT, TORQUE_LIMIT, 2)
        self._write(REG_ACCELERATION, ACCELERATION, 1)
        self._write(REG_GOAL_SPEED, GOAL_SPEED, 2)
        # Hold where it is, so a restart doesn't drop or squeeze what it's holding
        self._write(REG_GOAL_POSITION, pos, 2)
        self._write(REG_TORQUE_ENABLE, 1, 1)

    @classmethod
    def connect(cls, exclude, quiet=False):
        """A Gripper on the first CH340 that isn't `exclude`, or None.
        quiet: say nothing when there's none (the once-a-second hot-plug scan)."""
        say = (lambda msg: None) if quiet else print
        port = find_gripper_port(exclude)
        if port is None:
            say("Gripper not found: no CH340 servo board - running without it")
            return None
        try:
            ser = serial.Serial(port, BAUD, timeout=0.02)
            if not cls._xfer(ser, PING):
                say(f"Gripper not found: no servo answered on {port} - running without it")
                ser.close()
                return None
            gripper = cls(ser)
        except Exception as e:
            say(f"Gripper not found: {e} - running without it")
            return None
        print(f"Gripper on {port} at {gripper._position}")
        return gripper

    def close(self):
        """Let go of the serial port (the board was unplugged; it may come back on a new one)."""
        try:
            self.ser.close()
        except Exception:
            pass

    def step(self, direction):
        """Move the goal one step toward closed (+1) or open (-1); 0 holds."""
        if direction == 0 or self._lost:
            return
        if self.limits is None:
            self._locked_notice()
            return
        lo, hi = sorted(self.limits)
        sign = CLOSE_SIGN * direction
        goal = self.goal + sign * TICKS_PER_STEP
        # Don't run more than MAX_LEAD_TICKS ahead of the servo in the direction
        # we're moving, but never pull the goal back against the button either.
        if sign > 0:
            goal = max(self.goal, min(goal, self._position + MAX_LEAD_TICKS))
        else:
            goal = min(self.goal, max(goal, self._position - MAX_LEAD_TICKS))
        goal = min(max(goal, lo), hi)
        if goal != self.goal:
            self.goal = goal
            self._write(REG_GOAL_POSITION, goal, 2)

    def home(self, clock=time.monotonic, sleep=time.sleep):
        """Find both hard stops by stalling into them, save limits just inside.

        Open stop first, then closed; ends at the open limit in position mode.
        Any failure locks the gripper (limits cleared and the file deleted), so
        only a successful homing unlocks it. Returns True on success.
        """
        print("Gripper homing: open stop, then closed stop")
        try:
            if self._lost:
                raise HomingError("servo isn't answering")
            if not self._set_angle_limits(0, 4095, sleep):
                raise HomingError("couldn't widen the servo's angle limits")
            self._write(REG_TORQUE_ENABLE, 0, 1)
            self._write(REG_MODE, 1, 1)        # wheel mode: free to search
            self._write(REG_TORQUE_LIMIT, HOME_TORQUE, 2)
            self._write(REG_GOAL_SPEED, 0, 2)
            self._write(REG_TORQUE_ENABLE, 1, 1)
            motion = self._read_motion()
            if motion is None or self._lost:
                raise HomingError("servo isn't answering")
            self._raw, self._u = motion[0], motion[0]
            open_u = self._find_stop(-CLOSE_SIGN, clock, sleep)
            closed_u = self._find_stop(CLOSE_SIGN, clock, sleep)
            if min(open_u, closed_u) // 4096 != max(open_u, closed_u) // 4096:
                raise HomingError("the stops straddle the servo's 0/4095 seam - re-mesh the gears")
            stroke = abs(open_u - closed_u)
            if stroke < MIN_STROKE:
                raise HomingError(f"stroke is only {stroke} ticks - jammed?")
            open_ticks = open_u % 4096 + CLOSE_SIGN * HOME_MARGIN
            closed_ticks = closed_u % 4096 - CLOSE_SIGN * HOME_MARGIN
            if not self._set_angle_limits(min(open_ticks, closed_ticks), max(open_ticks, closed_ticks), sleep):
                raise HomingError("couldn't write the servo's angle limits")
        except HomingError as e:
            print(f"Gripper homing failed: {e} - gripper locked")
            self._write(REG_GOAL_SPEED, 0, 2)
            self.limits = None
            clear_limits(self.limits_file)
            self._said_locked = True
            pos = self._read_position()
            if pos is not None:
                self._lost = False
                self._setup(pos)         # position mode, holding where it stopped
            return False

        self._setup(self._raw)
        self.goal = open_ticks
        self._write(REG_GOAL_POSITION, open_ticks, 2)
        save_limits(self.limits_file, open_ticks, closed_ticks)
        self.limits = (open_ticks, closed_ticks)
        self._said_locked = False
        print(f"Gripper homed: stops {open_u % 4096} (open) and {closed_u % 4096} (closed), "
              f"stroke {stroke * 360 / 4096:.0f} deg; limits {self.limits}")
        return True

    def _find_stop(self, sign, clock, sleep):
        """Spin one way at HOME_SPEED until it stalls; unwrapped position of the stop."""
        speed = HOME_SPEED | (0x8000 if sign < 0 else 0)
        self._write(REG_GOAL_SPEED, speed, 2)
        start = last_reply = clock()
        stopped_since = None
        while True:
            sleep(HOME_POLL)
            now = clock()
            if now - start > 4096 / HOME_SPEED + 1:
                raise HomingError("no stop within one turn - is the gearing connected?")
            motion = self._read_motion()
            if motion is None:
                if now - last_reply > 0.5:
                    raise HomingError("servo stopped answering")
                continue
            last_reply = now
            raw, spd = motion
            delta = raw - self._raw
            if delta > 2048:
                delta -= 4096
            elif delta < -2048:
                delta += 4096
            self._raw, self._u = raw, self._u + delta
            if now - start > 0.3 and abs(spd) < STALL_SPEED:
                stopped_since = stopped_since or now
                if now - stopped_since >= STALL_TIME:
                    self._write(REG_GOAL_SPEED, 0, 2)
                    return self._u
            else:
                stopped_since = None

    def _read_motion(self):
        """(position, signed speed) or None."""
        d = self._xfer(self.ser, READ, bytes([REG_PRESENT_POSITION, 4]), 4)
        if d is None:
            return None
        spd = d[2] | d[3] << 8
        return d[0] | d[1] << 8, -(spd & 0x7FFF) if spd & 0x8000 else spd

    def _set_angle_limits(self, lo, hi, sleep):
        """Write the servo's own angle limits (EEPROM) and verify by reading back.

        The reply to the second write goes missing while the servo is still
        storing the first (bench, 2026-11-29), so trust the read-back, not replies.
        """
        for addr, data in ((REG_LOCK, [0]), (REG_MIN_ANGLE, [lo & 0xFF, lo >> 8]),
                           (REG_MAX_ANGLE, [hi & 0xFF, hi >> 8]), (REG_LOCK, [1])):
            self._xfer(self.ser, WRITE, bytes([addr, *data]))
            sleep(0.02)
        got = [self._xfer(self.ser, READ, bytes([a, 2]), 2) for a in (REG_MIN_ANGLE, REG_MAX_ANGLE)]
        if got != [bytes([lo & 0xFF, lo >> 8]), bytes([hi & 0xFF, hi >> 8])]:
            return False
        # Left unlocked, every later mode write would go to flash. The re-lock is
        # the write most likely to be lost (it lands while reg 11 is storing).
        for _ in range(2):
            if self._xfer(self.ser, READ, bytes([REG_LOCK, 1]), 1) == b'\x01':
                return True
            sleep(0.05)
            self._xfer(self.ser, WRITE, bytes([REG_LOCK, 1]))
            sleep(0.02)
        return self._xfer(self.ser, READ, bytes([REG_LOCK, 1]), 1) == b'\x01'

    def position(self):
        """Present position in ticks; the last good reading if the servo doesn't answer."""
        was_lost = self._lost
        pos = self._read_position()
        if pos is None:
            return self._position
        if was_lost:
            print(f"Gripper back at {pos} - reapplying torque cap")
            self._lost = False
            self._setup(pos)
        self._position = pos
        return pos

    @staticmethod
    def _xfer(ser, instr, params=b'', reply_params=0):
        """Send a packet; return the reply's params, or None on a missing or bad reply."""
        try:
            ser.reset_input_buffer()
            ser.write(packet(SERVO_ID, instr, params))
            r = ser.read(6 + reply_params)
        except (serial.SerialException, OSError, termios.error):
            return None  # USB board unplugged
        if len(r) < 6 + reply_params or r[:3] != bytes([0xff, 0xff, SERVO_ID]):
            return None
        return r[5:5 + reply_params] if reply_params else b'\x00'

    def _read_position(self):
        d = self._xfer(self.ser, READ, bytes([REG_PRESENT_POSITION, 2]), 2)
        if d is None:
            self._mark_lost()
            return None
        return d[0] | d[1] << 8

    def _write(self, addr, value, size):
        data = bytes([value & 0xFF, value >> 8 & 0xFF][:size])
        if self._xfer(self.ser, WRITE, bytes([addr]) + data) is None:
            self._mark_lost()

    def _locked_notice(self):
        if not self._said_locked:
            print(LOCKED)
            self._said_locked = True

    def _mark_lost(self):
        if not self._lost:
            print("Gripper not answering - holding its last goal until it's back")
        self._lost = True

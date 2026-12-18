from core.robot import Arm


class RecordingSerial:
    def __init__(self):
        self.sent = []

    def write(self, data):
        self.sent.append(data.decode())


def make_stepping_arm():
    arm = Arm.__new__(Arm)  # skip the serial port
    arm.server = RecordingSerial()
    arm.encoders = [-1] * 5
    arm.calibration = {}
    arm.gripper = None
    arm.position = [0] * 6
    arm._limited = set()
    arm.unlimited_joint = None
    arm._read_state = lambda: None
    arm._read_gripper = lambda: None
    return arm


def move_fields(arm, action):
    arm.step(action)
    return [int(v) for v in arm.server.sent[-1].split()[1:]]


def test_spinner_creeps_at_homing_speed():
    arm = make_stepping_arm()
    assert move_fields(arm, [0, 0, 0, 0, 0.15, 0])[4] >= 10000


def test_spinner_full_speed_unchanged():
    arm = make_stepping_arm()
    assert move_fields(arm, [0, 0, 0, 0, 1.0, 0])[4] == 200


def test_shoulder_slowest_unchanged():
    arm = make_stepping_arm()
    assert move_fields(arm, [0, 0.1, 0, 0, 0, 0])[1] == 1800


def test_step_keeps_the_action_after_limits():
    # The dashboard shows what the arm was sent: a joint it can't see is held at 0
    from core import robot
    arm = make_stepping_arm()
    arm.calibration = {1: robot._derive(1, 943)}  # shoulder calibrated, but no reading
    arm.step([0.5, 0.8, 0, 0, 0, 0])
    assert list(arm.last_action) == [0.5, 0.0, 0, 0, 0, 0]


def simulate_spinner_to_limit(seconds=3.0, latency_s=0.2, accel=4000.0, dt=0.02):
    """Full stick toward +90 on the spinner, with the encoder reading latency_s stale
    and the firmware's acceleration ramp. Returns the furthest angle reached."""
    from collections import deque
    from core import robot
    arm = make_stepping_arm()
    arm.calibration = {4: robot._derive(4, 0)}
    now = [0.0]
    arm.clock = lambda: now[0]
    pos, vel, peak = 0.0, 0.0, 0.0  # deg, steps/s
    readings = deque()
    for _ in range(int(seconds / dt)):
        readings.append((now[0], pos))
        while readings[0][0] < now[0] - latency_s:
            readings.popleft()
        arm.encoders = [-1, -1, -1, -1, round(readings[0][1] * 4096 / 360) % 4096]
        delay = move_fields(arm, [0, 0, 0, 0, 1.0, 0])[4]
        target = 0.0 if delay == 0 else min(1e6 / abs(delay), 1200) * (1 if delay > 0 else -1)
        step = accel * dt
        vel = min(vel + step, target) if target > vel else max(vel - step, target)
        pos += vel / (3200 / 360) * dt
        peak = max(peak, pos)
        now[0] += dt
    return peak


def test_spinner_never_overshoots_its_limit():
    # Stale encoder + firmware ramp: braking must start from where the joint
    # really is, not where the old reading says (review 2026-12-01: was +20 deg)
    assert simulate_spinner_to_limit() <= 90.0


def test_spinner_still_gets_close_to_its_limit():
    assert simulate_spinner_to_limit() >= 85.0

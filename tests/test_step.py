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

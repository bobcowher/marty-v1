from test_calibration import make_arm


class FakeMega:
    in_waiting = 0

    def __init__(self):
        self.sent = []

    def write(self, data):
        self.sent.append(data)


class FakeGripper:

    def __init__(self, position):
        self._position = position
        self.steps = []

    def step(self, direction):
        self.steps.append(direction)

    def position(self):
        return self._position


def arm_with(gripper):
    arm = make_arm([-1] * 5, {})
    arm.server = FakeMega()
    arm.enforce_limits = False
    arm.position = [0] * 5 + [90]
    arm.gripper = gripper
    return arm


def test_step_drives_gripper_and_reports_its_position():
    arm = arm_with(gripper=FakeGripper(position=777))
    pos = arm.step([0, 0, 0, 0, 0, 1])
    assert arm.gripper.steps == [1]
    assert pos[5] == 777
    assert arm.server.sent[-1].endswith(b' 0\n')


def test_step_without_gripper_still_moves_the_arm():
    arm = arm_with(gripper=None)
    arm.step([0, 0, 0, 0, 0, 1])
    assert arm.server.sent[-1].startswith(b'MOVE')
    assert arm.server.sent[-1].endswith(b' 0\n')


def test_get_position_reports_gripper():
    arm = arm_with(gripper=FakeGripper(position=500))
    assert arm.get_position()[5] == 500


def test_stop_stops_the_gripper():
    # In wheel mode a spinning gripper keeps spinning after the process exits
    arm = arm_with(gripper=FakeGripper(position=500))
    arm.stop()
    assert arm.gripper.steps == [0]


def test_home_gripper_stops_the_arm_then_homes():
    g = FakeGripper(position=500)
    g.home = lambda: True
    arm = arm_with(gripper=g)
    assert arm.home_gripper() is True
    assert arm.server.sent[-1].startswith(b'STOP')


def test_home_gripper_without_a_gripper_returns_none():
    assert arm_with(gripper=None).home_gripper() is None

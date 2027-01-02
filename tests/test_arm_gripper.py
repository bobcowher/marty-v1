from test_calibration import make_arm


class MockMega:
    in_waiting = 0

    def __init__(self):
        self.sent = []

    def write(self, data):
        self.sent.append(data)


class MockGripper:

    def __init__(self, position):
        self._position = position
        self.steps = []

    def step(self, direction):
        self.steps.append(direction)

    def position(self):
        return self._position


def arm_with(gripper):
    arm = make_arm([-1] * 5, {})
    arm.server = MockMega()
    arm._limited = set()
    arm.position = [0] * 5 + [90]
    arm.gripper = gripper
    return arm


def test_step_drives_gripper_and_reports_its_position():
    arm = arm_with(gripper=MockGripper(position=777))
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
    arm = arm_with(gripper=MockGripper(position=500))
    assert arm.get_position()[5] == 500


def test_home_gripper_stops_the_arm_then_homes():
    g = MockGripper(position=500)
    g.home = lambda: True
    arm = arm_with(gripper=g)
    assert arm.home_gripper() is True
    assert arm.server.sent[-1].startswith(b'STOP')


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Scanner:
    """Stands in for Gripper.connect: returns whatever is 'plugged in'."""

    def __init__(self):
        self.plugged = None
        self.calls = []

    def __call__(self, exclude, quiet=False):
        self.calls.append((exclude, quiet))
        return self.plugged


def hot_plug_arm(gripper=None):
    arm = arm_with(gripper)
    arm.clock = Clock()
    arm._gripper_scan = Scanner()
    arm._mega_port = '/dev/ttyACM0'
    return arm


def test_gripper_plugged_in_later_is_picked_up():
    arm = hot_plug_arm()
    arm.step([0] * 6)
    assert arm.gripper is None
    arm._gripper_scan.plugged = MockGripper(position=640)
    arm.clock.t += 1.0
    pos = arm.step([0] * 6)
    assert arm.gripper is arm._gripper_scan.plugged
    assert pos[5] == 640


def test_scan_skips_the_mega_quietly_at_most_once_a_second():
    arm = hot_plug_arm()
    for _ in range(10):
        arm.step([0] * 6)
        arm.clock.t += 0.05
    assert arm._gripper_scan.calls == [('/dev/ttyACM0', True)]


class LosableGripper(MockGripper):
    def __init__(self, position):
        super().__init__(position)
        self._lost = False
        self.closed = False

    def close(self):
        self.closed = True


def test_gripper_silent_for_a_second_is_dropped_and_scanned_for():
    g = LosableGripper(position=500)
    arm = hot_plug_arm(g)
    g._lost = True
    arm.step([0] * 6)
    arm.clock.t += 0.9
    arm.step([0] * 6)
    assert arm.gripper is g
    arm.clock.t += 0.1
    arm.step([0] * 6)
    assert arm.gripper is None and g.closed
    arm._gripper_scan.plugged = MockGripper(position=510)
    arm.clock.t += 1.0
    arm.step([0] * 6)
    assert arm.gripper is arm._gripper_scan.plugged


def test_brief_dropout_keeps_the_gripper():
    g = LosableGripper(position=500)
    arm = hot_plug_arm(g)
    g._lost = True
    arm.step([0] * 6)
    arm.clock.t += 0.9
    g._lost = False
    arm.step([0] * 6)
    g._lost = True
    arm.clock.t += 0.5
    arm.step([0] * 6)
    assert arm.gripper is g and not g.closed


class MegaWithLines(MockMega):
    """A Mega with STATE lines waiting; its 6th number is the old PWM servo's angle, always 90."""

    def __init__(self, *lines):
        super().__init__()
        self.lines = list(lines)

    @property
    def in_waiting(self):
        return len(self.lines)

    def readline(self):
        return self.lines.pop(0)


def test_a_late_state_line_leaves_the_gripper_position_alone():
    """joint_pos() reads the Mega too, without asking the gripper again (2027-01-02)."""
    arm = arm_with(gripper=MockGripper(position=3803))
    arm.get_position()
    del arm._read_state  # the real one, not make_arm's stub
    arm.server = MegaWithLines(b'STATE 134 -39 899 2326 1199 90 1373 3238 3882 1271 3119\r\n')
    arm.joint_pos()
    assert arm.position == [134, -39, 899, 2326, 1199, 3803]
    assert arm.encoders == [1373, 3238, 3882, 1271, 3119]

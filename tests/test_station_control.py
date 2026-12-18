import time

from pygame_controllers import State

from station.control import ControlLoop, SnapshotPad


class Ticker:
    def __init__(self, fail_on=()):
        self.ticks = 0
        self.fail_on = set(fail_on)

    def tick(self):
        self.ticks += 1
        if self.ticks in self.fail_on:
            raise RuntimeError("one bad tick")


def test_loop_ticks_at_rate_and_survives_an_exception():
    t = Ticker(fail_on={3})
    loop = ControlLoop(t, hz=50)
    loop.start()
    time.sleep(0.5)
    loop.stop()
    assert 18 <= t.ticks <= 30, t.ticks          # ~25 at 50 Hz, and it kept going past tick 3
    n = t.ticks
    time.sleep(0.1)
    assert t.ticks == n                           # stopped


class Pad:
    name = '8BitDo'
    quit_requested = False

    def __init__(self, state):
        self.state = state

    def read(self):
        return self.state

    def pressed(self, name):
        return False


def test_snapshot_pad_reports_what_the_recorder_last_read():
    pad = SnapshotPad(Pad(State(left_x=0.5, ready=True)))
    assert pad.info() is None                     # nothing read yet
    pad.read()
    info = pad.info()
    assert info['connected'] and info['name'] == '8BitDo' and info['left_x'] == 0.5
    assert pad.pressed('Start') is False          # everything else passes through


def test_snapshot_pad_without_a_pad_says_not_connected():
    pad = SnapshotPad(Pad(State(connected=False)))
    pad.read()
    assert pad.info() == {'connected': False, 'name': None}


class FlakyRobot:
    """Ticks fail with TimeoutError (marty unreachable) while offline is True."""

    def __init__(self):
        self.offline = True
        self.ticks = 0

    def tick(self):
        self.ticks += 1
        if self.offline:
            raise TimeoutError("no state from main.py")


def run_until(loop, cond, timeout=2.0):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        time.sleep(0.01)


def test_loop_waits_quietly_for_the_robot_then_says_when_it_arrives():
    robot, lines = FlakyRobot(), []
    loop = ControlLoop(robot, hz=100, robot='marty.local', log=lines.append)
    loop.start()
    run_until(loop, lambda: robot.ticks >= 10)
    robot.offline = False
    n = robot.ticks
    run_until(loop, lambda: robot.ticks >= n + 5)
    robot.offline = True
    n = robot.ticks
    run_until(loop, lambda: robot.ticks >= n + 5)
    loop.stop()
    assert lines == ["Waiting for marty.local (is marty.service running?)...",
                     "Connected to marty.local",
                     "Waiting for marty.local (is marty.service running?)..."]


def test_snapshot_pad_says_once_when_there_is_no_pad_and_when_it_drops():
    lines = []
    pad = Pad(State(connected=False))
    snap = SnapshotPad(pad, log=lines.append)
    snap.read(); snap.read()
    pad.state = State(ready=True)
    snap.read(); snap.read()
    pad.state = State(connected=False)
    snap.read(); snap.read()
    assert lines == ["No station pad yet: plug one in any time",
                     "Station pad disconnected: plug one in any time"]


class SlowBuzzPad(Pad):
    def __init__(self):
        super().__init__(State(ready=True))
        self.buzzed = []

    def buzz(self, pulses=1, **kw):
        time.sleep(0.5 * pulses)          # what pygame_controllers does: sleeps through the pulses
        self.buzzed.append(pulses)


def test_buzz_never_blocks_the_control_loop():
    # A blocking buzz on keep stopped marty's homing: no hello for 0.5-1.5 s (2026-12-07)
    pad = SlowBuzzPad()
    snap = SnapshotPad(pad, log=lambda m: None)
    t = time.monotonic()
    snap.buzz(3)
    assert time.monotonic() - t < 0.05
    run_until(None, lambda: pad.buzzed == [3], timeout=3)
    assert pad.buzzed == [3]

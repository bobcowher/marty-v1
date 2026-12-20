"""Claude's tools, called through a real MCP client against a fake main.py and camera."""
import threading
import time

import anyio
import pytest

pytest.importorskip('mcp')
from mcp import Client

from marty_client import Marty
from marty_mcp import server as tools
from test_marty_env import FakeRobot


class PoseRobot(FakeRobot):
    """FakeRobot that answers pose messages: done unless reason(name, offset) says why not."""

    def __init__(self, answer=True):
        self.reason = lambda name, offset: None
        self.answer = answer
        self.handled = 0
        super().__init__()
        self.update(poses={'forward': [0, 20, 60, 0, 0]}, pose_moves=[],
                    pose_rules={'scan_angle': 30.0, 'speed': 0.5, 'direct_joints': [0], 'unfold_order': [3, 2, 0, 1, 4]})
        self.poser = threading.Thread(target=self.pose, daemon=True)
        self.poser.start()

    def pose(self):
        while not self.stop.is_set():
            asked = self.kinds('pose')
            for m in asked[self.handled:]:
                why = self.reason(m['name'], m['base_offset'])
                status = ('failed' if why else 'done') if self.answer else 'moving'
                self.update(pose_moves=[{'client': m['client'], 'seq': m['seq'], 'name': m['name'],
                                         'status': status, 'reason': why}])
                self.handled += 1
            time.sleep(0.005)


@pytest.fixture
def robot():
    r = PoseRobot()
    yield r
    r.close()


def call(robot, name, **args):
    def connect():
        return Marty('127.0.0.1', role='claude', state_port=robot.state_port, control_port=robot.control_port,
                     camera_port=robot.camera_port, command_port=1)

    async def go():
        async with Client(tools.build(connect=connect)) as client:
            return await client.call_tool(name, args)
    return anyio.run(go)


def kinds(result):
    return [c.type for c in result.content]


def text(result):
    return ' '.join(c.text for c in result.content if c.type == 'text')


def test_look_returns_a_picture_and_moves_nothing(robot):
    r = call(robot, 'look')
    assert not r.is_error and kinds(r) == ['text', 'image']
    assert r.content[1].mime_type == 'image/jpeg' and 'shoulder 2' in text(r)
    assert robot.received == []


def test_look_from_waits_for_a_steady_picture(robot):
    start = time.monotonic()
    r = call(robot, 'look_from', pose='forward')
    assert kinds(r) == ['text', 'image']
    assert time.monotonic() - start > tools.SETTLE_S
    assert [(m['name'], m['base_offset']) for m in robot.kinds('pose')] == [('forward', 0.0)]


def test_scan_is_three_turns_of_the_base(robot):
    r = call(robot, 'scan', pose='forward')
    assert kinds(r).count('image') == 3
    assert [m['base_offset'] for m in robot.kinds('pose')] == [-30.0, 0.0, 30.0]


def test_a_scan_that_stops_returns_what_it_saw(robot):
    robot.reason = lambda name, offset: "Base stopped turning" if offset > 0 else None
    r = call(robot, 'scan', pose='forward')
    assert not r.is_error and kinds(r).count('image') == 2 and 'Base stopped turning' in text(r)


def test_claude_is_told_why_the_arm_didnt_move(robot):
    robot.reason = lambda name, offset: "a demo is in progress"
    r = call(robot, 'look_from', pose='forward')
    assert r.is_error and 'a demo is in progress' in text(r)


def test_a_frozen_camera_is_an_error_not_an_old_picture(robot, monkeypatch):
    monkeypatch.setattr(tools, 'STALE_S', -1.0)
    monkeypatch.setattr(Marty, 'state_age_s', lambda self: -2.0)
    r = call(robot, 'look')
    assert r.is_error and 'old' in text(r)


def test_cancelling_stops_the_hellos_that_keep_the_arm_moving():
    robot = PoseRobot(answer=False)
    try:
        def connect():
            return Marty('127.0.0.1', role='claude', state_port=robot.state_port,
                         control_port=robot.control_port, camera_port=robot.camera_port, command_port=1)

        async def go():
            async with Client(tools.build(connect=connect)) as client:
                with anyio.move_on_after(1.0):
                    await client.call_tool('look_from', {'pose': 'forward'})
                await anyio.sleep(0.4)
                before = len(robot.kinds('hello'))
                await anyio.sleep(0.6)
                return before, len(robot.kinds('hello'))
        before, after = anyio.run(go)
        assert before > 0 and after == before
    finally:
        robot.close()


def test_list_poses_and_go_home(robot):
    assert 'forward: base 0, shoulder 20' in text(call(robot, 'list_poses'))
    assert 'home' in text(call(robot, 'go_home')) and robot.kinds('home')


def test_the_tools_are_only_these_five(robot):
    async def go():
        async with Client(tools.build()) as client:
            return {t.name for t in (await client.list_tools()).tools}
    assert anyio.run(go) == {'look', 'look_from', 'scan', 'list_poses', 'go_home'}

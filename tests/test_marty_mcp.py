"""The agent tools, called through a real MCP client against the real station app (FakeMarty
behind it, and fakes for the recorder's pose moves and lab's VLA server)."""
import threading
import time
from pathlib import Path

import anyio
import pytest

pytest.importorskip('mcp')
try:
    from mcp import Client  # mcp 2.x
except ImportError:
    Client = None
pytestmark = pytest.mark.skipif(Client is None, reason="mcp 1.x: see test_marty_mcp_v1.py")

from camera.client import Frame
from marty_mcp import server as tools
from station.app import create_app
from test_station_app import FakeMarty


class Bench:
    """The station app over a FakeMarty. Pose moves finish at once unless reason(name, offset)
    says why not (or hold is set); each finished move takes a newer picture."""

    def __init__(self):
        self.marty = FakeMarty()
        self.t = 100.0
        self.homes = 0
        self.poses_asked = []
        self.reason = lambda name, offset: None
        self.hold = False
        self.home_hook = None  # instead of getting home
        self.lab = {'state': 'idle', 'run': None, 'last': None}
        self.model = {'path': '/models/pick.pth', 'loading': None, 'error': None, 'chunk_size': 16}
        self.ckpts = [{'name': n, 'path': f'{d}/{n}', 'size': 54_700_000, 'modified': 1797890000.0 - i}
                      for i, (d, n) in enumerate([('/models', 'stack.pth'), ('/models', 'pick.pth'),
                                                  ('/old', 'pick.pth'), ('/models', 'broken.pth')])]
        self.lab_asked = []
        self.publish()
        self.app = create_app(self.marty, go_pose=self.go_pose, pose_progress=self.progress,
                              home=self.home, vla=self.vla).test_client()

    def publish(self, **extra):
        self.t += 1.0
        self.marty.push({'t': self.t, 'joint_pos': [0.0, 2.0, 3.0, 4.0, 5.0], 'homing': False,
                         'homes_completed': self.homes, 'poses': {'forward': [0, 20, 60, 0, 0]},
                         'pose_rules': {'scan_angle': 30.0}, **extra})
        self.marty.push_frame(Frame(seq=int(self.t), t=self.t + 0.6, width=640, height=360, jpeg=b'\xff\xd8jpeg'))

    def go_pose(self, name, offset):
        self.poses_asked.append((name, offset))
        return len(self.poses_asked)

    def progress(self, ask):
        name, offset = self.poses_asked[ask - 1]
        if self.hold:
            return {'status': 'moving', 'reason': None}
        why = self.reason(name, offset)
        if why is None:
            self.publish()
        return {'status': 'failed' if why else 'done', 'reason': why}

    def home(self):
        if self.home_hook:
            return self.home_hook()
        self.homes += 1
        threading.Timer(0.3, self.publish).start()

    def vla(self, msg):
        self.lab_asked.append(msg)
        if msg['kind'] == 'run':
            if self.lab['run']:
                return {'ok': False, 'error': 'busy'}
            self.lab.update(state='running', run={'id': 1, 'text': msg['text'], 'started': time.time()})
            return {'ok': True, 'id': 1}
        if msg['kind'] == 'stop':
            self.end('stopped')
            return {'ok': True}
        if msg['kind'] == 'checkpoints':
            return {'ok': True, 'checkpoints': self.ckpts, 'loaded': self.model['path']}
        if msg['kind'] == 'load':
            if self.lab['run']:
                return {'ok': False, 'error': 'busy'}
            self.model['loading'] = msg['path']
            threading.Timer(0.3, self.loaded, [msg['path']]).start()
            return {'ok': True}
        return {'ok': True, 'marty': 'up', 'execute_steps': 10, 'model': dict(self.model), **self.lab}

    def loaded(self, path):
        if path.endswith('broken.pth'):
            self.model.update(loading=None, error='broken.pth: RuntimeError: bad weights')
        else:
            self.model.update(path=path, loading=None, error=None)

    def end(self, result):
        run = self.lab['run']
        self.lab.update(state='idle', run=None, last={**run, 'result': result, 'steps': 42})

    def fetch(self, method, path, body=None):
        r = self.app.open(path, method=method, json=body)
        return r.status_code, dict(r.headers), r.data


@pytest.fixture
def bench():
    return Bench()


def call(bench, name, **args):
    async def go():
        async with Client(tools.build(fetch=bench.fetch)) as client:
            return await client.call_tool(name, args)
    return anyio.run(go)


def kinds(result):
    return [c.type for c in result.content]


def text(result):
    return ' '.join(c.text for c in result.content if c.type == 'text')


def test_look_returns_a_picture_and_moves_nothing(bench):
    r = call(bench, 'look')
    assert not r.is_error and kinds(r) == ['text', 'image']
    assert r.content[1].mime_type == 'image/jpeg' and 'shoulder 2' in text(r)
    assert bench.poses_asked == [] and bench.marty.received == []


def test_look_from_waits_for_a_picture_taken_after_the_arm_stopped(bench):
    r = call(bench, 'look_from', pose='forward')
    assert kinds(r) == ['text', 'image'] and bench.poses_asked == [('forward', 0.0)]


def test_scan_is_three_turns_of_the_base(bench):
    r = call(bench, 'scan', pose='forward')
    assert kinds(r).count('image') == 3
    assert [offset for _, offset in bench.poses_asked] == [-30.0, 0.0, 30.0]


def test_a_scan_that_stops_returns_what_it_saw(bench):
    bench.reason = lambda name, offset: "Base stopped turning" if offset > 0 else None
    r = call(bench, 'scan', pose='forward')
    assert not r.is_error and kinds(r).count('image') == 2 and 'Base stopped turning' in text(r)


def test_the_agent_is_told_why_the_arm_didnt_move(bench):
    bench.reason = lambda name, offset: "a demo started"
    r = call(bench, 'look_from', pose='forward')
    assert r.is_error and 'a demo started' in text(r)


def test_a_frozen_camera_is_an_error_not_an_old_picture(bench):
    bench.marty.push({'t': 500.0})   # state moves on, the picture doesn't
    r = call(bench, 'look')
    assert r.is_error and 'old' in text(r)


def test_no_station_is_a_clear_error():
    async def go():
        async with Client(tools.build('http://127.0.0.1:9')) as client:
            return await client.call_tool('look', {})
    r = anyio.run(go)
    assert r.is_error and "Can't reach the station" in text(r)


def test_cancelling_a_move_stops_the_arm(bench):
    bench.hold = True

    async def go():
        async with Client(tools.build(fetch=bench.fetch)) as client:
            with anyio.move_on_after(0.5):
                await client.call_tool('look_from', {'pose': 'forward'})
            await anyio.sleep(0.3)
    anyio.run(go)
    assert {'cmd': 'stop_pose'} in bench.marty.received


def test_list_poses_and_go_home(bench):
    assert 'forward: base 0, shoulder 20' in text(call(bench, 'list_poses'))
    r = call(bench, 'go_home')
    assert not r.is_error and 'home' in text(r) and bench.homes == 1


def test_go_home_reports_a_failed_homing(bench):
    def fail():
        threading.Timer(0.2, lambda: bench.publish(homes_failed=1, home_error='no encoder reading on Elbow')).start()
    bench.home_hook = fail
    r = call(bench, 'go_home')
    assert r.is_error and 'no encoder reading on Elbow' in text(r)


def test_a_task_can_be_run_followed_and_stopped(bench):
    r = call(bench, 'run_task', task='pick up the cube')
    assert not r.is_error and 'Run 1 started' in text(r)
    assert bench.lab_asked[-1] == {'kind': 'run', 'text': 'pick up the cube', 'source': 'agent'}
    assert 'already going' in text(call(bench, 'run_task', task='again'))

    r = call(bench, 'run_status')
    assert kinds(r) == ['text', 'text', 'image'] and 'Lab is running' in text(r) and 'pick.pth' in text(r)

    r = call(bench, 'stop_run')
    assert 'Stopped' in text(r) and "ended 'stopped' after 42 steps" in text(r)
    assert 'Nothing is running' in text(call(bench, 'stop_run'))


def test_run_status_can_wait_for_the_run_to_end(bench):
    call(bench, 'run_task', task='pick up the cube')
    threading.Timer(0.6, bench.end, ['done']).start()
    start = time.monotonic()
    r = call(bench, 'run_status', wait_s=10, picture=False)
    assert 0.5 < time.monotonic() - start < 5 and kinds(r) == ['text']
    assert "Lab is idle" in text(r) and "ended 'done'" in text(r)


def test_lab_refusals_are_explained(bench):
    bench.vla = lambda msg: {'ok': False, 'error': 'no model loaded'}
    bench.app = create_app(bench.marty, vla=bench.vla).test_client()
    assert "RUN tab" in text(call(bench, 'run_task', task='pick up the cube'))


def test_the_tools_are_these(bench):
    async def go():
        async with Client(tools.build(fetch=bench.fetch)) as client:
            return {t.name for t in (await client.list_tools()).tools}
    assert anyio.run(go) == {'look', 'look_from', 'scan', 'list_poses', 'go_home',
                             'run_task', 'run_status', 'stop_run', 'list_models', 'load_model'}


def test_list_models_marks_the_loaded_one(bench):
    r = text(call(bench, 'list_models'))
    assert r.index('stack.pth') < r.index('pick.pth  <- loaded') and '55 MB' in r


def test_load_model_waits_until_it_is_loaded(bench):
    r = call(bench, 'load_model', model='stack')
    assert not r.is_error and 'Loaded stack.pth' in text(r) and '16 steps' in text(r)
    assert {'kind': 'load', 'path': '/models/stack.pth'} in bench.lab_asked
    assert bench.model['path'] == '/models/stack.pth'


def test_load_model_needs_a_name_lab_has_and_one_that_is_unique(bench):
    assert 'no checkpoint' in text(call(bench, 'load_model', model='nope'))
    r = text(call(bench, 'load_model', model='pick.pth'))
    assert 'matches 2' in r and '/old/pick.pth' in r
    assert not call(bench, 'load_model', model='/old/pick.pth').is_error


def test_a_failed_load_says_why_and_what_is_still_loaded(bench):
    r = call(bench, 'load_model', model='broken')
    assert r.is_error and 'bad weights' in text(r) and 'Loaded now: pick.pth' in text(r)


def test_load_model_is_refused_mid_run(bench):
    call(bench, 'run_task', task='pick up the cube')
    r = call(bench, 'load_model', model='stack')
    assert r.is_error and 'already going' in text(r)


def test_the_station_docs_page_lists_every_tool(bench):
    """station/static/docs.html is what people and agents read to set the tools up."""
    async def names():
        async with Client(tools.build(fetch=bench.fetch)) as client:
            return [t.name for t in (await client.list_tools()).tools]
    page = bench.app.get('/docs')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert html == (Path(__file__).parent.parent / 'station/static/docs.html').read_text()
    for name in anyio.run(names):
        assert f'<code>{name}</code>' in html, name

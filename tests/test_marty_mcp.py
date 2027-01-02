"""The agent tools, called through a real MCP client against the real station app (FakeMarty
behind it, and fakes for the recorder's pose moves and lab's VLA server)."""
import json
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
from station.runs import RunStore
from test_station_app import FakeMarty
from test_station_runs import NOON, record


class Bench:
    """The station app over a FakeMarty. Pose moves finish at once unless reason(name, offset)
    says why not (or hold is set); each finished move takes a newer picture."""

    def __init__(self, runs=None):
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
                              home=self.home, vla=self.vla,
                              runs=RunStore(str(runs)) if runs else None).test_client()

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
                             'run_task', 'run_status', 'stop_run', 'list_models', 'load_model',
                             'list_runs', 'view_run'}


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


# ---- recordings ---------------------------------------------------------------------------

def times(result):
    """The time each frame's caption gives."""
    return [float(c.text.split(' s, step')[0]) for c in result.content if c.type == 'text' and ' s, step' in c.text]


def test_list_runs_says_what_each_run_did(tmp_path):
    record(tmp_path, steps=40)
    record(tmp_path, at=NOON + 86400, task='put it down', result='done')
    bench = Bench(tmp_path)
    lines = text(call(bench, 'list_runs')).splitlines()
    assert ['put it down' in line for line in lines if line.startswith('2027')] == [True, False]
    older = lines[-1]
    for part in ('2027-01-02_12-00-00', "'pick up the cube'", 'stopped', '2.0 s', 'pick.pth'):
        assert part in older, part
    day = text(call(bench, 'list_runs', day='2027-01-02'))
    assert 'pick up the cube' in day and 'put it down' not in day
    assert 'No runs recorded on 2026-12-31' in text(call(bench, 'list_runs', day='2026-12-31'))


def test_list_runs_stops_at_50_and_says_so(tmp_path):
    for i in range(52):
        record(tmp_path, at=NOON + i, steps=0)
    shown = text(call(Bench(tmp_path), 'list_runs'))
    assert shown.count('pick.pth') == 50 and '2 older' in shown


def test_view_run_spreads_frames_over_the_whole_run(tmp_path):
    record(tmp_path, steps=100)
    r = call(Bench(tmp_path), 'view_run')
    assert kinds(r).count('image') == 8
    assert times(r)[0] == 0.0 and times(r)[-1] == 5.0 and times(r) == sorted(set(times(r)))
    for part in ("'pick up the cube'", 'stopped', 'step 100', 'shoulder 2', 'Gripper 0.50',
                 'Asked: [0.50, 0.50', 'Applied: [0.25, 0.25'):
        assert part in text(r), part


def test_view_run_zooms_into_a_range(tmp_path):
    name = record(tmp_path, steps=100)
    r = call(Bench(tmp_path), 'view_run', run=name, start_s=2.0, end_s=3.0, frames=5)
    assert times(r) == [2.0, 2.25, 2.5, 2.75, 3.0]


def test_view_run_takes_the_time_as_people_write_it(tmp_path):
    record(tmp_path)
    record(tmp_path, at=NOON + 60)
    assert '2027-01-02_12-00-00' in text(call(Bench(tmp_path), 'view_run', run='2027-01-02 12:00:00'))


def test_view_run_gives_at_most_12_frames(tmp_path):
    record(tmp_path, steps=100)
    r = call(Bench(tmp_path), 'view_run', frames=50)
    assert kinds(r).count('image') == 12 and '12 is the most' in text(r)


def test_a_short_run_gives_each_frame_once(tmp_path):
    record(tmp_path, steps=2)
    assert times(call(Bench(tmp_path), 'view_run')) == [0.0, 0.05, 0.1]
    assert kinds(call(Bench(tmp_path), 'view_run', frames=0)).count('image') == 1


def test_a_range_past_the_end_says_how_long_the_run_was(tmp_path):
    record(tmp_path, steps=100)
    r = call(Bench(tmp_path), 'view_run', start_s=60)
    assert r.is_error and '5.0 s long' in text(r)


def test_a_run_with_no_pictures_says_how_it_ended(tmp_path):
    (tmp_path / '2027-01-02_12-00-00').mkdir()
    (tmp_path / '2027-01-02_12-00-00' / 'run.json').write_text(
        '{"task": "x", "source": "agent", "model": null, "result": "error: no frames", "steps": 0, "seconds": 0.0, "dropped": 0}')
    r = call(Bench(tmp_path), 'view_run')
    assert not r.is_error and 'error: no frames' in text(r) and 'no pictures' in text(r)


def test_a_joint_without_a_reading_is_unknown(tmp_path):
    name = record(tmp_path, steps=0)
    lines = (tmp_path / name / 'steps.jsonl').read_text().replace('"gripper": 0.5', '"gripper": null').replace('10.0', 'null')
    (tmp_path / name / 'steps.jsonl').write_text(lines)
    shown = text(call(Bench(tmp_path), 'view_run'))
    assert 'base unknown' in shown and 'Gripper unknown' in shown


def test_dropped_steps_and_the_video_link_are_mentioned(tmp_path):
    name = record(tmp_path)
    path = tmp_path / name / 'run.json'
    path.write_text(path.read_text().replace('"dropped": 0', '"dropped": 7'))
    shown = text(call(Bench(tmp_path), 'view_run'))
    assert '7 steps are missing' in shown and f'http://lab.local:8090/runs/{name}/video' in shown


def test_run_status_names_the_recording(bench):
    bench.lab['last'] = {'id': 1, 'text': 'x', 'result': 'stopped', 'steps': 4, 'recording': '2027-01-02_12-00-00'}
    assert '2027-01-02_12-00-00' in text(call(bench, 'run_status'))


def test_an_unknown_run_points_at_list_runs(tmp_path):
    record(tmp_path)
    for name in ('2020-01-01_00-00-00', '../server.json', 'yesterday'):
        r = call(Bench(tmp_path), 'view_run', run=name)
        assert r.is_error and 'list_runs' in text(r), name


def test_no_recordings_yet(tmp_path):
    assert 'No runs recorded' in text(call(Bench(tmp_path / 'none'), 'list_runs'))
    r = call(Bench(tmp_path / 'none'), 'view_run')
    assert r.is_error and 'No runs recorded' in text(r)


def edit_steps(tmp_path, name, change):
    path = tmp_path / name / 'steps.jsonl'
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for r in rows:
        change(r)
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows))


def captions(result):
    return [c.text for c in result.content if c.type == 'text' and ' s, step' in c.text]


def test_captions_say_which_pictures_the_policy_looked_at(tmp_path):
    """It looks once every execute_steps steps (8 here) and acts on that plan in between."""
    record(tmp_path, steps=20)
    r = call(Bench(tmp_path), 'view_run', start_s=0.4, end_s=0.55, frames=4)
    looked, *planned = captions(r)
    assert 'step 8' in looked and 'The policy looked at this picture' in looked
    assert len(planned) == 3 and all('planned from the picture at step 8 (0.40 s)' in c for c in planned)
    assert '8 steps per plan' in text(r)


def test_a_wide_view_prefers_pictures_the_policy_looked_at(tmp_path):
    record(tmp_path, steps=100)
    *seen, last = captions(call(Bench(tmp_path), 'view_run'))
    assert all('The policy looked at this picture' in c for c in seen)
    assert 'step 100' in last and 'The run ended here' in last


def test_a_plan_cut_by_the_range_still_names_its_picture(tmp_path):
    record(tmp_path, steps=20)
    assert 'planned from the picture at step 8 (0.40 s)' in text(call(Bench(tmp_path), 'view_run', start_s=0.5, end_s=0.5))


@pytest.mark.parametrize('driver, says', [('pad', "the robot's own pad was driving"), ('homing', 'the arm was homing'),
                                          ('pose', 'the arm was going to a saved pose'), (None, 'the arm was sent nothing')])
def test_captions_say_why_an_action_was_not_applied(tmp_path, driver, says):
    name = record(tmp_path, steps=1)
    edit_steps(tmp_path, name, lambda r: r.update(applied=None, driver=driver))
    caption = captions(call(Bench(tmp_path), 'view_run'))[0]
    assert f'Applied: none, {says}' in caption


def test_captions_flag_an_old_picture(tmp_path):
    name = record(tmp_path, steps=1)
    assert 'behind' not in text(call(Bench(tmp_path), 'view_run'))
    edit_steps(tmp_path, name, lambda r: r.update(frame_age_ms=900.0))
    assert 'The picture was 0.9 s behind' in text(call(Bench(tmp_path), 'view_run'))


def test_an_unrecorded_run_is_not_mistaken_for_an_older_one(tmp_path):
    record(tmp_path)
    bench = Bench(tmp_path)
    bench.lab['last'] = {'id': 9, 'text': 'stack them', 'result': 'timeout', 'steps': 42, 'recording': None}
    assert 'not recorded' in text(call(bench, 'run_status'))
    latest = text(call(bench, 'view_run'))
    assert "newest run ('stack them') was not recorded" in latest and 'older' in latest
    assert 'not recorded' not in text(call(bench, 'view_run', run='2027-01-02_12-00-00'))


def test_an_older_vla_server_gets_no_warning(tmp_path):
    record(tmp_path)
    bench = Bench(tmp_path)
    bench.lab['last'] = {'id': 9, 'text': 'x', 'result': 'timeout', 'steps': 42}   # no 'recording' at all
    assert 'not recorded' not in text(call(bench, 'run_status')) + text(call(bench, 'view_run'))

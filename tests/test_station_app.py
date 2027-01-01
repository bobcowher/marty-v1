"""The station's web app, against a FakeMarty (the interface layer stands in for marty)."""
import json
import threading
import time

import pytest

from camera.client import Frame
from station.app import create_app

MAC = 'AA:BB:CC:DD:EE:FF'
NOT_RESPONDING = {'ok': False, 'error': 'main.py not responding'}


class FakeMarty:
    """marty_client.Marty as the app uses it. reply(cmd) decides command() answers."""

    def __init__(self, reply=lambda cmd: {'ok': True}):
        self.reply = reply
        self.received = []
        self._state, self._seq = None, 0
        self._frame = None
        self._cond = threading.Condition()

    def command(self, cmd, timeout_s=1.0):
        self.received.append(cmd)
        return self.reply(cmd)

    def push(self, state):
        with self._cond:
            self._state, self._seq = state, self._seq + 1
            self._cond.notify_all()

    def push_frame(self, frame):
        with self._cond:
            self._frame = frame
            self._cond.notify_all()

    @property
    def state_seq(self):
        return self._seq

    def wait_state(self, after_seq, timeout_s):
        with self._cond:
            self._cond.wait_for(lambda: self._seq > after_seq, timeout_s)
            return self._state, self._seq

    def state_age_s(self):
        return 0.0 if self._state else float('inf')

    def latest_frame(self):
        return self._frame

    def wait_frame(self, after, timeout_s):
        with self._cond:
            self._cond.wait_for(lambda: self._frame is not None and self._frame is not after, timeout_s)
            return self._frame if self._frame is not after else None

    def frame_rate(self):
        return 30.0 if self._frame else 0.0

    def frame_age_s(self):
        return 0.0 if self._frame else float('inf')


ROBOT_PAD = {'connected': True, 'name': 'Logitech Dual Action'}


def app_with(marty=None, **kw):
    marty = marty or FakeMarty()
    return marty, create_app(marty, **kw).test_client()


def test_state_is_503_before_main_py_publishes():
    _, client = app_with()
    r = client.get('/api/state')
    assert r.status_code == 503 and r.get_json() == {'error': 'no state from main.py'}


def test_state_carries_station_pad_and_robot_pad():
    station_pad = {'connected': True, 'name': '8BitDo'}
    marty, client = app_with(pad_info=lambda: station_pad)
    marty.push({'message': 'hi', 'pad': ROBOT_PAD})
    body = client.get('/api/state').get_json()
    assert body['message'] == 'hi' and body['pad'] == station_pad and body['robot_pad'] == ROBOT_PAD


def test_without_a_station_pad_the_page_shows_none():
    marty, client = app_with()
    marty.push({'pad': ROBOT_PAD})
    body = client.get('/api/state').get_json()
    assert body['pad'] == {'connected': False, 'name': None} and body['robot_pad'] == ROBOT_PAD


def test_commands_are_forwarded():
    marty, client = app_with()
    assert client.post('/api/calibrate/2').get_json() == {'ok': True}
    client.post('/api/cancel')
    client.post('/api/home_gripper')
    client.post('/api/task', json={'task': 'pick up the cup'})
    assert marty.received == [{'cmd': 'calibrate', 'joint': 2}, {'cmd': 'cancel'}, {'cmd': 'home_gripper'},
                              {'cmd': 'set_task', 'task': 'pick up the cup'}]


def test_session_commands_are_forwarded():
    marty, client = app_with()
    for cmd in ('start', 'done', 'keep', 'discard', 'fumble'):
        assert client.post(f'/api/session/{cmd}').status_code == 200
    assert client.post('/api/session/explode').status_code == 404
    assert client.post('/api/session/held').status_code == 404  # the recorder's, not the page's
    assert marty.received == [{'cmd': 'session', 'command': c} for c in ('start', 'done', 'keep', 'discard', 'fumble')]


def test_command_to_unreachable_main_py_is_504():
    _, client = app_with(FakeMarty(reply=lambda cmd: dict(NOT_RESPONDING)))
    r = client.post('/api/cancel')
    assert r.status_code == 504 and r.get_json() == NOT_RESPONDING


def test_command_while_another_is_in_flight_is_refused():
    release = threading.Event()

    def reply(cmd):
        if cmd['cmd'] == 'home_gripper':
            release.wait(2)
        return {'ok': True}
    marty = FakeMarty(reply)
    app = create_app(marty)
    t = threading.Thread(target=lambda: app.test_client().post('/api/home_gripper'), daemon=True)
    t.start()
    time.sleep(0.1)
    r = app.test_client().post('/api/calibrate/1')
    assert r.status_code == 409 and r.get_json() == {'ok': False, 'error': 'busy: another command is running'}
    release.set()
    t.join()


def test_page_is_served():
    _, client = app_with()
    r = client.get('/')
    assert r.status_code == 200 and b'/static/hud.js' in r.data
    assert client.get('/static/hud.js').status_code == 200
    assert client.get('/static/hud.css').status_code == 200


def test_stream_sends_state():
    marty, client = app_with()
    marty.push({'message': 'first', 'pad': ROBOT_PAD})
    r = client.get('/api/stream', buffered=False)
    assert r.mimetype == 'text/event-stream'
    marty.push({'message': 'live', 'pad': ROBOT_PAD})
    line = next(c for c in map(bytes.decode, r.response) if c.startswith('data:'))
    assert json.loads(line[5:])['message'] in ('first', 'live')
    r.close()


def test_stream_keeps_alive_with_no_state():
    _, client = app_with()
    r = client.get('/api/stream', buffered=False)
    assert next(iter(r.response)).decode() == ': keep-alive\n\n'
    r.close()


def test_stream_is_throttled_to_25hz():
    marty, client = app_with()
    marty.push({'n': -1, 'pad': ROBOT_PAD})
    stop = threading.Event()

    def flood():
        n = 0
        while not stop.is_set():
            marty.push({'n': n, 'pad': ROBOT_PAD})
            n += 1
            time.sleep(0.01)
    threading.Thread(target=flood, daemon=True).start()
    r = client.get('/api/stream', buffered=False)
    events, start = 0, time.monotonic()
    for chunk in r.response:
        if chunk.decode().startswith('data:'):
            events += 1
        if time.monotonic() - start > 1.0:
            break
    stop.set()
    r.close()
    assert 10 <= events <= 30


def live_camera(marty, fps, stop):
    seq = 0
    while not stop.is_set():
        marty.push_frame(Frame(seq=seq, t=seq / fps, width=640, height=360, jpeg=b'\xff\xd8%d\xff\xd9' % seq))
        seq += 1
        time.sleep(1 / fps)


def count_video_parts(client, seconds=1.0):
    r = client.get('/video', buffered=False)
    parts = iter(r.response)
    first = next(parts)
    n, start = 0, time.monotonic()
    while time.monotonic() - start < seconds:
        next(parts)
        n += 1
    r.close()
    return first, n


def test_video_relays_frames_uncapped_by_default():
    marty, client = app_with()
    stop = threading.Event()
    threading.Thread(target=live_camera, args=(marty, 50, stop), daemon=True).start()
    try:
        first, n = count_video_parts(client)
        assert b'Content-Type: image/jpeg' in first and b'\xff\xd8' in first
        assert n >= 30
        status = client.get('/api/camera').get_json()
        assert status['frames'] and (status['width'], status['height']) == (640, 360) and status['fps'] > 0
    finally:
        stop.set()


def test_video_cap_when_asked():
    marty, client = app_with(video_min_gap_s=0.1)
    stop = threading.Event()
    threading.Thread(target=live_camera, args=(marty, 50, stop), daemon=True).start()
    try:
        _, n = count_video_parts(client)
        assert 7 <= n <= 11, n
    finally:
        stop.set()


def test_camera_status_without_camera():
    _, client = app_with()
    assert client.get('/api/camera').get_json()['frames'] is False


def bt_marty(job_takes_s=0.3, ok=True):
    """main.py's bt commands: a job finishes job_takes_s after it starts."""
    jobs = {'n': 0, 'started': None, 'action': None}

    def reply(cmd):
        if cmd.get('cmd') != 'bt':
            return {'ok': True}
        a = cmd['action']
        if a == 'devices':
            done = jobs['started'] and time.monotonic() - jobs['started'] >= job_takes_s
            last = ({'job': jobs['n'], 'action': jobs['action'], 'mac': MAC, 'ok': ok,
                     'steps': [{'step': jobs['action'], 'ok': ok, 'output': ''}]} if done else None)
            return {'ok': True, 'devices': [{'mac': MAC, 'name': 'pad', 'paired': True, 'connected': False}],
                    'scanning': False, 'busy': None if done or not jobs['started'] else jobs['action'], 'last': last}
        if a == 'scan':
            return {'ok': True, 'job': None}
        if cmd.get('mac') != MAC:
            return {'ok': False, 'error': f"not a Bluetooth address: {cmd.get('mac')!r}"}
        jobs['n'] += 1
        jobs['started'], jobs['action'] = time.monotonic(), a
        return {'ok': True, 'job': jobs['n']}
    return FakeMarty(reply)


def test_bt_pair_waits_for_its_job():
    marty, client = app_with(bt_marty())
    start = time.monotonic()
    r = client.post(f'/api/bt/pair/{MAC}')
    assert time.monotonic() - start >= 0.25
    assert r.status_code == 200 and r.get_json() == {'ok': True, 'steps': [{'step': 'pair', 'ok': True, 'output': ''}]}
    assert {'cmd': 'bt', 'action': 'pair', 'mac': MAC} in marty.received


def test_bt_failed_job_is_not_ok():
    _, client = app_with(bt_marty(ok=False))
    assert client.post(f'/api/bt/connect/{MAC}').get_json()['ok'] is False


def test_bt_bad_mac_is_400_and_never_sent():
    marty, client = app_with(bt_marty())
    assert client.post('/api/bt/pair/not-a-mac').status_code == 400
    assert client.post('/api/bt/forget/AA:BB').status_code == 400
    assert not [c for c in marty.received if c.get('action') in ('pair', 'forget')]


def test_bt_devices_and_scan():
    marty, client = app_with(bt_marty())
    body = client.get('/api/bt/devices').get_json()
    assert body['scanning'] is False and body['devices'][0]['mac'] == MAC
    assert client.post('/api/bt/scan').get_json()['ok'] is True


def test_stats_reports_the_dataset_and_which_task_is_current():
    summary = {'total': {'demos': 3, 'today': 1, 'seconds': 9.0},
               'tasks': [{'task': 'pick_up_the_stapler', 'description': 'Pick up the stapler', 'demos': 3}]}
    _, client = app_with(stats=lambda: summary)
    body = client.get('/api/stats?task=Pick up the Stapler!').get_json()
    assert body['total'] == summary['total'] and body['tasks'] == [{**summary['tasks'][0], 'linked': None}]
    assert body['current'] == 'pick_up_the_stapler'
    assert client.get('/api/stats').get_json()['current'] is None


def test_rename_task_renames_and_reports():
    calls = []

    def rename(task, description):
        calls.append((task, description))
        return {'task': 'put_the_purple_block_in_the_box', 'moved': 4, 'merged': True}
    _, client = app_with(rename=rename)
    r = client.post('/api/rename_task', json={'task': 'put_the_purple_cube_in_the_box',
                                              'description': 'Put the purple block in the box'})
    assert r.status_code == 200
    assert r.get_json() == {'ok': True, 'task': 'put_the_purple_block_in_the_box', 'moved': 4, 'merged': True}
    assert calls == [('put_the_purple_cube_in_the_box', 'Put the purple block in the box')]


@pytest.mark.parametrize('error, status', [(ValueError("no task 'x'"), 400), (FileExistsError("clash"), 409),
                                           (RuntimeError("a demo is in progress"), 409)])
def test_rename_task_refusals_come_back_as_errors(error, status):
    def rename(task, description):
        raise error
    _, client = app_with(rename=rename)
    r = client.post('/api/rename_task', json={'task': 'x', 'description': 'Y'})
    assert r.status_code == status and r.get_json() == {'ok': False, 'error': str(error)}


def test_rename_task_needs_both_fields():
    _, client = app_with(rename=lambda t, d: pytest.fail("called"))
    assert client.post('/api/rename_task', json={'task': 'x'}).status_code == 400


def test_phrases_are_read_and_written_per_task():
    stored = {}

    def get_phrases(task):
        return stored.get(task, {'train': [], 'eval': []})

    def set_phrases(task, train, eval_):
        stored[task] = {'train': train, 'eval': eval_}
    _, client = app_with(get_phrases=get_phrases, set_phrases=set_phrases)
    r = client.post('/api/phrases/pick_up_the_cup', json={'train': ["Grab the cup"], 'eval': ["Lift the cup"]})
    assert r.status_code == 200 and r.get_json()['ok']
    assert client.get('/api/phrases/pick_up_the_cup').get_json() == {
        'ok': True, 'task': 'pick_up_the_cup', 'train': ["Grab the cup"], 'eval': ["Lift the cup"]}


def test_phrase_refusals_come_back_as_400():
    def refuse(*a):
        raise ValueError("in both TRAIN and EVAL: Grab it")
    _, client = app_with(get_phrases=refuse, set_phrases=refuse)
    r = client.post('/api/phrases/cup', json={'train': ["Grab it"], 'eval': ["Grab it"]})
    assert r.status_code == 400 and 'Grab it' in r.get_json()['error']
    assert client.get('/api/phrases/cup').status_code == 400


def test_phrases_need_two_lists_of_text():
    _, client = app_with(get_phrases=lambda t: {}, set_phrases=lambda *a: None)
    assert client.post('/api/phrases/cup', json={'train': "Grab it"}).status_code == 400
    assert client.post('/api/phrases/cup', json={'train': [1], 'eval': []}).status_code == 400


# ---- RUN tab: relayed to the VLA server on lab (2026-12-13) ---------------------------------

def vla_app(reply=None, set_mode=None):
    sent = []

    def vla(msg):
        sent.append(msg)
        return reply or {'ok': True}
    _, client = app_with(vla=vla, set_mode=set_mode)
    return client, sent


def test_vla_requests_are_relayed_to_lab():
    client, sent = vla_app()
    assert client.get('/api/vla/status').get_json() == {'ok': True}
    client.get('/api/vla/checkpoints')
    client.post('/api/vla/load', json={'path': '/c/a.pth'})
    client.post('/api/vla/run', json={'text': ' pick up the cube '})
    client.post('/api/vla/stop')
    assert sent == [{'kind': 'status'}, {'kind': 'checkpoints'}, {'kind': 'load', 'path': '/c/a.pth'},
                    {'kind': 'run', 'text': ' pick up the cube ', 'source': 'station'}, {'kind': 'stop'}]


def test_lab_errors_come_back_to_the_page():
    client, _ = vla_app(reply={'ok': False, 'error': 'lab not answering'})
    r = client.get('/api/vla/status')
    assert r.status_code == 200 and r.get_json()['error'] == 'lab not answering'


def test_unknown_vla_request_is_404():
    client, _ = vla_app()
    assert client.post('/api/vla/checkin', json={'host': 'x'}).status_code == 404


def test_no_lab_configured():
    _, client = app_with()
    assert client.get('/api/vla/status').get_json() == {'ok': False, 'error': 'no lab configured'}


def test_mode_switch_reaches_the_recorder_and_refusals_come_back():
    modes = []

    def set_mode(mode):
        if mode == 'run' and modes and modes[-1] == 'busy':
            raise RuntimeError('a demo is in progress: keep or discard it first')
        modes.append(mode)
    client, _ = vla_app(set_mode=set_mode)
    assert client.post('/api/mode', json={'mode': 'run'}).get_json() == {'ok': True}
    assert client.post('/api/mode', json={'mode': 'bogus'}).status_code == 400
    modes.append('busy')
    r = client.post('/api/mode', json={'mode': 'run'})
    assert r.status_code == 409 and 'demo is in progress' in r.get_json()['error']


def test_home_asks_the_recorder():
    calls = []
    _, client = app_with(home=lambda: calls.append('home'))
    r = client.post('/api/home')
    assert r.status_code == 200 and r.get_json() == {'ok': True, 'homes_completed': 0} and calls == ['home']


def test_home_mid_demo_is_refused():
    def home():
        raise RuntimeError("a demo is in progress: keep or discard it first")
    _, client = app_with(home=home)
    r = client.post('/api/home')
    assert r.status_code == 409 and 'demo' in r.get_json()['error']


def test_pad_posts_reach_the_station_pad():
    seen = []

    def pad_update(msg, host):
        seen.append((msg, host))
        return {'ok': True, 'driving': True, 'buzz': 1}
    _, client = app_with(pad_update=pad_update)
    r = client.post('/api/pad', json={'browser': 'a', 'axes': [0, 0, 0, 0]})
    assert r.status_code == 200 and r.get_json() == {'ok': True, 'driving': True, 'buzz': 1}
    assert seen == [({'browser': 'a', 'axes': [0, 0, 0, 0]}, '127.0.0.1')]


def test_pad_post_without_a_browser_pad_is_404():
    _, client = app_with()
    assert client.post('/api/pad', json={'browser': 'a'}).status_code == 404


def test_steps_per_plan_is_a_setting_on_lab():
    client, sent = vla_app(reply={'ok': True, 'execute_steps': 16})
    assert client.post('/api/vla/settings', json={'execute_steps': 16}).get_json()['execute_steps'] == 16
    client.post('/api/vla/run', json={'text': 'pick up the cube'})
    assert sent == [{'kind': 'settings', 'execute_steps': 16},   # lab checks it against the model
                    {'kind': 'run', 'text': 'pick up the cube', 'source': 'station'}]


def test_volume_reads_and_sets_marty_speaker():
    level = {'n': 40}

    def reply(cmd):
        if cmd.get('cmd') == 'volume' and 'level' in cmd:
            level['n'] = cmd['level']
        return {'ok': True, 'level': level['n']}
    marty, client = app_with(FakeMarty(reply))
    assert client.get('/api/volume').get_json() == {'ok': True, 'level': 40}
    assert client.post('/api/volume', json={'level': 65}).get_json() == {'ok': True, 'level': 65}
    assert {'cmd': 'volume', 'level': 65} in marty.received


def test_volume_says_when_marty_is_not_answering():
    _, client = app_with(FakeMarty(lambda cmd: {'ok': False, 'error': 'main.py not responding'}))
    assert client.get('/api/volume').status_code == 504


# ---- poses --------------------------------------------------------------------------------------
@pytest.mark.parametrize('action, body, cmd', [
    ('save', {'name': 'forward'}, {'cmd': 'save_pose', 'name': 'forward', 'replace': False}),
    ('save', {'name': 'forward', 'replace': True}, {'cmd': 'save_pose', 'name': 'forward', 'replace': True}),
    ('delete', {'name': 'forward'}, {'cmd': 'delete_pose', 'name': 'forward'}),
    ('rules', {'rules': {'speed': 0.3}}, {'cmd': 'set_rules', 'rules': {'speed': 0.3}}),
    ('reset_rules', {}, {'cmd': 'reset_rules'})])
def test_pose_changes_go_to_marty(action, body, cmd):
    marty, client = app_with()
    assert client.post(f'/api/poses/{action}', json=body).get_json() == {'ok': True}
    assert marty.received == [cmd]


def test_pose_go_goes_through_the_recorder():
    went = []
    marty, client = app_with(go_pose=lambda name, offset: went.append((name, offset)) or len(went))
    assert client.post('/api/poses/go', json={'name': 'forward'}).get_json() == {'ok': True, 'id': 1}
    assert client.post('/api/poses/go', json={'name': 'forward', 'base_offset': -30}).get_json()['id'] == 2
    assert went == [('forward', 0.0), ('forward', -30.0)] and marty.received == []
    assert client.post('/api/poses/go', json={}).status_code == 400
    for bad in (61, -61, True, '30', float('nan')):
        assert client.post('/api/poses/go', json={'name': 'forward', 'base_offset': bad}).status_code == 400, bad
    assert client.post('/api/poses/explode', json={}).status_code == 404


def test_pose_go_is_refused_mid_demo():
    def busy(name, offset):
        raise RuntimeError("a demo is in progress")
    _, client = app_with(go_pose=busy)
    r = client.post('/api/poses/go', json={'name': 'forward'})
    assert r.status_code == 409 and 'demo' in r.get_json()['error']


def test_a_pose_move_can_be_followed_and_stopped():
    marty, client = app_with(pose_progress=lambda ask: {'status': 'moving', 'reason': None})
    marty.push({'t': 12.5})
    assert client.get('/api/poses/move/3').get_json() == {'status': 'moving', 'reason': None, 't': 12.5}
    assert client.post('/api/poses/stop').get_json() == {'ok': True}
    assert marty.received == [{'cmd': 'stop_pose'}]


def test_home_says_how_many_homes_marty_had_finished():
    marty, client = app_with(home=lambda: None)
    marty.push({'homes_completed': 4})
    assert client.post('/api/home').get_json() == {'ok': True, 'homes_completed': 4}


def test_frame_is_the_newest_jpeg_with_when_it_was_taken():
    marty, client = app_with()
    assert client.get('/api/frame').status_code == 503
    marty.push({'t': 101.0})
    marty.push_frame(Frame(seq=1, t=100.5, width=640, height=360, jpeg=b'\xff\xd8one'))
    r = client.get('/api/frame')
    assert r.status_code == 200 and r.mimetype == 'image/jpeg' and r.data == b'\xff\xd8one'
    assert r.headers['X-Frame-T'] == '100.500' and r.headers['X-Frame-Age-S'] == '0.50'


def test_frame_after_waits_for_a_newer_picture():
    marty, client = app_with()
    marty.push({'t': 101.0})
    marty.push_frame(Frame(seq=1, t=100.0, width=640, height=360, jpeg=b'old'))
    later = threading.Timer(0.2, marty.push_frame, [Frame(seq=2, t=101.2, width=640, height=360, jpeg=b'new')])
    later.start()
    assert client.get('/api/frame?after=101.0').data == b'new'


def test_frame_after_with_no_new_picture_is_an_error_not_an_old_one(monkeypatch):
    import station.app
    monkeypatch.setattr(station.app, 'FRAME_WAIT_S', 0.2)
    marty, client = app_with()
    marty.push({'t': 101.0})
    marty.push_frame(Frame(seq=1, t=100.0, width=640, height=360, jpeg=b'old'))
    assert client.get('/api/frame?after=101.0').status_code == 504


def test_a_run_says_who_asked():
    sent = []
    _, client = app_with(vla=lambda msg: sent.append(msg) or {'ok': True, 'id': 1})
    client.post('/api/vla/run', json={'text': 'pick up the cube', 'source': 'agent'})
    client.post('/api/vla/run', json={'text': 'pick up the cube', 'source': 'someone'})
    assert [m['source'] for m in sent] == ['agent', 'station']


def test_dismissing_the_base_sensor_alarm_goes_to_marty():
    marty, client = app_with()
    assert client.post('/api/clear_slip').get_json() == {'ok': True}
    assert marty.received == [{'cmd': 'clear_slip'}]

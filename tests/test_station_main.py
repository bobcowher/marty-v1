from pygame_controllers import State

from station.__main__ import make_station
from test_station_app import FakeMarty


class NoPad:
    name = None
    quit_requested = False

    def read(self):
        return State(connected=False)

    def pressed(self, name):
        return False

    def clear_presses(self):
        pass

    def buzz(self, *a, **kw):
        pass


def test_station_starts_without_a_pad(tmp_path):
    marty = FakeMarty()
    app, loop = make_station(marty, NoPad(), root=str(tmp_path))
    client = app.test_client()
    assert client.get('/').status_code == 200
    marty.push({'pad': {'connected': True, 'name': 'Logitech Dual Action'}})
    body = client.get('/api/state').get_json()
    assert body['robot_pad']['connected'] and body['pad'] == {'connected': False, 'name': None}


def test_station_stats_read_the_recording_root(tmp_path):
    (tmp_path / 'open_the_drawer').mkdir()      # a task folder with no shards yet
    app, _ = make_station(FakeMarty(), NoPad(), root=str(tmp_path))
    body = app.test_client().get('/api/stats').get_json()
    assert body['total']['demos'] == 0 and body['tasks'] == []


def save_shard(root, task):
    import numpy as np
    from marty_v1_data.dataset import DatasetShard
    s = DatasetShard(10, task, control_hz=20, gripper_present=False, calibration={}, marty_commit='',
                     data_commit='', root=str(root))
    info = {'jpeg': b'\xff\xd8', 'applied_action': None, 'link_ok': True, 'state_t': 0.0, 'frame_t': 0.0,
            'client_t': 0.0, 'frame_age_ms': 0.0, 'obs_age_ms': 0.0}
    s.store({'joint_pos': np.zeros(6, np.float32), 'joint_vel': np.zeros(6, np.float32)}, np.zeros(6), info,
            done=False, exclude_action=False)
    s.save()


def test_station_renames_a_task_in_the_recording_root(tmp_path):
    save_shard(tmp_path, "Pick up the purple cube")
    app, _ = make_station(FakeMarty(), NoPad(), root=str(tmp_path))
    client = app.test_client()
    r = client.post('/api/rename_task', json={'task': 'pick_up_the_purple_cube',
                                              'description': 'Pick up the purple block'})
    assert r.get_json()['ok'] is True
    tasks = client.get('/api/stats').get_json()['tasks']
    assert [(t['task'], t['description']) for t in tasks] == [('pick_up_the_purple_block', 'Pick up the purple block')]


def test_station_refuses_to_rename_during_a_demo(tmp_path):
    save_shard(tmp_path, "Pick up the purple cube")
    app, loop = make_station(FakeMarty(), NoPad(), root=str(tmp_path))
    loop.recorder.mode = 'recording'
    r = app.test_client().post('/api/rename_task', json={'task': 'pick_up_the_purple_cube', 'description': 'X'})
    assert r.status_code == 409 and 'demo' in r.get_json()['error']
    assert (tmp_path / 'pick_up_the_purple_cube').is_dir()


def test_station_phrases_live_in_the_task_folder(tmp_path):
    import json
    save_shard(tmp_path, "Pick up the cup")
    app, _ = make_station(FakeMarty(), NoPad(), root=str(tmp_path))
    client = app.test_client()
    r = client.post('/api/phrases/pick_up_the_cup', json={'train': ["Grab the cup"], 'eval': []})
    assert r.status_code == 200
    saved = json.loads((tmp_path / 'pick_up_the_cup' / 'phrases.json').read_text())
    assert saved == {'train': ["Grab the cup"], 'eval': []}
    # The task's own description always trains, so the page lists it first
    assert client.get('/api/phrases/pick_up_the_cup').get_json()['train'] == ["Pick up the cup", "Grab the cup"]


def test_station_refuses_phrases_for_a_task_that_is_not_there(tmp_path):
    app, _ = make_station(FakeMarty(), NoPad(), root=str(tmp_path))
    client = app.test_client()
    assert client.get('/api/phrases/nope').status_code == 400
    assert client.post('/api/phrases/..', json={'train': [], 'eval': []}).status_code in (400, 404)
    assert not (tmp_path / 'nope').exists()


def test_station_takes_a_browser_pad(tmp_path):
    from station.browser_pad import BrowserPad
    marty = FakeMarty()
    app, loop = make_station(marty, root=str(tmp_path))   # the browser's pad is the station's pad
    assert isinstance(loop.recorder.pad._pad, BrowserPad)
    client = app.test_client()
    reply = client.post('/api/pad', json={'browser': 'tab1', 'name': 'Pad', 'axes': [0, 0, 0, 0],
                                          'buttons': {}, 'pressed': [], 'dpad': [0, 0]}).get_json()
    assert reply['driving'] is True
    loop.recorder.pad.read()  # the control loop's read
    marty.push({})
    pad = client.get('/api/state').get_json()['pad']
    assert pad['connected'] and pad['where'] == 'browser' and pad['browser'] == 'tab1'


class FakeRelay:
    def __init__(self, marty, robot):
        self.marty, self.robot, self.started = marty, robot, False

    def start(self):
        self.started = True


class AgedMarty:
    def __init__(self, age):
        self.age = age

    def state_age_s(self):
        return self.age


def test_start_relay_checks_in_while_marty_is_up():
    import threading
    from station.__main__ import start_relay
    calls, done = [], threading.Event()

    def checkin(lab, host, up, log):
        calls.append((lab, host, up))
        done.set()
    marty = AgedMarty(0.5)
    relay = start_relay(marty, 'marty.local', 'lab.local:5570', relay_cls=FakeRelay, checkin=checkin,
                        here=lambda lab: True)
    assert relay.started and relay.robot == 'marty.local'
    assert done.wait(2)
    lab, host, up = calls[0]
    assert (lab, host) == ('lab.local:5570', '127.0.0.1') and up() is True  # beside it: loopback, not
    # whichever of lab's interfaces lab.local resolved to (a Docker bridge once; a change reopens the link)
    marty.age = 3.0
    assert up() is False


def test_start_relay_without_lab_does_not_check_in():
    from station.__main__ import start_relay
    calls = []
    start_relay(AgedMarty(0.5), 'marty.local', None, relay_cls=FakeRelay, checkin=lambda *a, **k: calls.append(a))
    assert calls == []


def test_taken_ports_say_no_relay():
    import pytest
    import zmq
    from station.__main__ import start_relay

    def taken(marty, robot):
        raise zmq.ZMQError(98, 'Address already in use')
    with pytest.raises(SystemExit, match='--no-relay'):
        start_relay(AgedMarty(0.5), 'marty.local', None, relay_cls=taken)


def test_a_station_away_from_the_vla_server_does_not_check_in():
    # The desktop's recording station and lab's would take turns naming themselves, and the
    # VLA server reopens its marty link whenever the name changes: only the one beside it does
    from station.__main__ import start_relay
    calls = []
    start_relay(AgedMarty(0.5), 'marty.local', 'lab.local:5570', relay_cls=FakeRelay,
                checkin=lambda *a, **k: calls.append(a), here=lambda lab: False)
    assert calls == []


def test_on_this_machine_means_loopback_or_our_own_address():
    from station.__main__ import on_this_machine
    assert on_this_machine('127.0.0.1:5570', resolve=lambda h: '127.0.0.1', mine=lambda lab: '127.0.0.1')
    assert on_this_machine('lab.local:5570', resolve=lambda h: '192.168.1.30', mine=lambda lab: '192.168.1.30')
    assert not on_this_machine('lab.local:5570', resolve=lambda h: '192.168.1.30', mine=lambda lab: '192.168.1.58')
    def unresolvable(h):
        raise OSError('Name or service not known')
    assert not on_this_machine('lab.local:5570', resolve=unresolvable, mine=lambda lab: '192.168.1.58')


def test_the_station_has_no_usb_pad_option():
    # Pads come through the browser only: polling for a USB pad froze lab's station 0.4 s
    # every 5 s (an SDL rescan as the station user), stopping the arm (2026-12-14)
    import subprocess, sys
    out = subprocess.run([sys.executable, '-m', 'station', '--help'], capture_output=True, text=True).stdout
    assert 'usb' not in out.lower() and '--robot' in out


STACK, UNSTACK = "Stack the cubes", "Take the cubes apart"


def test_station_links_tasks_and_shows_them_in_the_stats(tmp_path):
    save_shard(tmp_path, STACK)
    app, _ = make_station(FakeMarty(), NoPad(), root=str(tmp_path))
    client = app.test_client()
    assert client.post('/api/link', json={'task': STACK, 'partner': UNSTACK}).get_json() == {'ok': True}
    body = client.get('/api/stats', query_string={'task': UNSTACK}).get_json()
    assert body['linked'] == STACK and [t['linked'] for t in body['tasks']] == [UNSTACK]
    assert client.post('/api/link', json={'task': STACK, 'partner': None}).get_json() == {'ok': True}
    body = client.get('/api/stats', query_string={'task': STACK}).get_json()
    assert body['linked'] is None and [t['linked'] for t in body['tasks']] == [None]


def test_station_refuses_a_bad_link(tmp_path):
    app, _ = make_station(FakeMarty(), NoPad(), root=str(tmp_path))
    for body in ({'task': STACK, 'partner': STACK}, {'task': STACK}, {'partner': STACK}, {'task': 1, 'partner': STACK}):
        r = app.test_client().post('/api/link', json=body)
        assert r.status_code == 400 and r.get_json()['ok'] is False


def test_a_rename_on_the_station_keeps_the_link(tmp_path):
    save_shard(tmp_path, STACK)
    app, _ = make_station(FakeMarty(), NoPad(), root=str(tmp_path))
    client = app.test_client()
    client.post('/api/link', json={'task': STACK, 'partner': UNSTACK})
    assert client.post('/api/rename_task', json={'task': 'stack_the_cubes', 'description': 'Pile them up'}).get_json()['ok']
    assert client.get('/api/stats', query_string={'task': UNSTACK}).get_json()['linked'] == 'Pile them up'


def test_the_recorders_swap_sets_martys_task_or_says_why_not(tmp_path):
    import pytest
    replies = {'ok': True}
    marty = FakeMarty(reply=lambda cmd: replies)
    app, loop = make_station(marty, NoPad(), root=str(tmp_path))
    with pytest.raises(RuntimeError, match='linked'):
        loop.recorder.swap_task(STACK)
    assert marty.received == []
    app.test_client().post('/api/link', json={'task': STACK, 'partner': UNSTACK})
    assert loop.recorder.swap_task(STACK) == UNSTACK
    assert marty.received == [{'cmd': 'set_task', 'task': UNSTACK}]
    replies = {'ok': False, 'error': 'main.py not responding'}
    with pytest.raises(RuntimeError, match='not responding'):
        loop.recorder.swap_task(STACK)


def test_an_unreadable_links_file_does_not_hide_the_demos(tmp_path):
    save_shard(tmp_path, STACK)
    (tmp_path / 'linked_tasks.json').write_text('{oops')
    app, _ = make_station(FakeMarty(), NoPad(), root=str(tmp_path))
    body = app.test_client().get('/api/stats').get_json()
    assert body['total']['demos'] == 1 and 'linked_tasks.json' in body['links_error']

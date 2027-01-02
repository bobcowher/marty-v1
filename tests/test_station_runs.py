"""Run recordings as the station serves them, from folders the real recorder wrote."""
import json
import time

import pytest

from station.runs import RunStore
from test_station_app import FakeMarty
from station.app import create_app
from vla_server.recorder import RunRecorder

NOON = time.mktime((2027, 1, 2, 12, 0, 0, 0, 0, -1))


def seen(i):
    return ({'joint_pos': [10.0 + i, 2, 3, 4, 5, 0.5]},
            {'state_t': 50 + i / 20, 'jpeg': b'jpeg %d' % i, 'frame_age_ms': 40.0,
             'applied_action': [0.25] * 6, 'action_source': 'client'})


def record(root, at=NOON, steps=3, task='pick up the cube', result='stopped', finish=True, recorder=None):
    """A run of steps steps (and its last observation) recorded at `at`; its name."""
    recorder = recorder or RunRecorder(str(root), now=lambda: at, free=lambda: 1e12)
    rec = recorder.start(
        {'text': task, 'source': 'agent', 'execute_steps': 8, 'started': at}, '/models/pick.pth')
    for i in range(steps):
        rec.step(i, *seen(i), [0.5] * 6, seen(i + 1)[1])
    if finish:
        rec.finish(result, steps, *seen(steps))
        rec.join(5)
    else:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            runs = RunStore(str(root)).list()
            if runs and len(RunStore(str(root)).get(rec.name)['steps']) >= steps:
                break
            time.sleep(0.01)
    return rec.name


def client(root, current=None, lab=True, last=None):
    def vla(msg):
        if not lab:
            return {'ok': False, 'error': 'lab not answering'}
        return {'ok': True, 'run': {'recording': current} if current else None, 'last': last}
    return create_app(FakeMarty(), runs=RunStore(str(root)), vla=vla).test_client()


def test_runs_are_listed_newest_first(tmp_path):
    a, b = record(tmp_path), record(tmp_path, at=NOON + 60, task='put it down', result='done')
    reply = client(tmp_path).get('/api/runs').get_json()
    assert reply['ok'] and [r['name'] for r in reply['runs']] == [b, a]
    assert reply['runs'][0]['task'] == 'put it down' and reply['runs'][0]['result'] == 'done'
    assert reply['runs'][1]['seconds'] == 0.15


def test_ten_runs_in_one_second_list_in_the_order_they_ran(tmp_path):
    one = RunRecorder(str(tmp_path), now=lambda: NOON, free=lambda: 1e12)
    names = [record(tmp_path, steps=0, recorder=one) for _ in range(11)]
    assert [r['name'] for r in RunStore(str(tmp_path)).list()] == names[::-1]


def test_no_runs_folder_is_an_empty_list(tmp_path):
    assert client(tmp_path / 'missing').get('/api/runs').get_json() == {'ok': True, 'runs': []}


def test_a_run_has_its_steps(tmp_path):
    name = record(tmp_path)
    run = client(tmp_path).get(f'/api/runs/{name}').get_json()['run']
    assert run['name'] == name and [s['step'] for s in run['steps']] == [0, 1, 2, 3]
    assert run['steps'][1]['joints'][0] == 11.0 and run['steps'][1]['asked'] == [0.5] * 6


def test_a_frame_is_the_jpeg_marty_sent(tmp_path):
    name = record(tmp_path)
    reply = client(tmp_path).get(f'/api/runs/{name}/frame/2')
    assert reply.data == b'jpeg 2' and reply.mimetype == 'image/jpeg'
    assert client(tmp_path).get(f'/api/runs/{name}/frame/99').status_code == 404


def test_a_half_written_last_line_is_skipped(tmp_path):
    name = record(tmp_path)
    with open(tmp_path / name / 'steps.jsonl', 'a') as f:
        f.write('{"step": 4, "t": 0.')
    assert [s['step'] for s in RunStore(str(tmp_path)).get(name)['steps']] == [0, 1, 2, 3]


def test_a_run_without_a_result_is_in_progress_or_interrupted(tmp_path):
    name = record(tmp_path, finish=False)
    assert client(tmp_path, current=name).get('/api/runs').get_json()['runs'][0]['result'] == 'in progress'
    assert client(tmp_path, current=name).get(f'/api/runs/{name}').get_json()['run']['result'] == 'in progress'
    assert client(tmp_path).get('/api/runs').get_json()['runs'][0]['result'] == 'interrupted'


def test_a_run_is_not_called_interrupted_on_a_guess(tmp_path):
    name = record(tmp_path, finish=False)
    unknown = client(tmp_path, lab=False).get(f'/api/runs/{name}').get_json()['run']['result']
    assert unknown == "no result yet (the VLA server isn't answering)"
    just_ended = client(tmp_path, last={'recording': name, 'result': 'timeout'})   # its run.json comes a moment later
    assert just_ended.get(f'/api/runs/{name}').get_json()['run']['result'] == 'timeout'
    assert just_ended.get('/api/runs').get_json()['runs'][0]['result'] == 'timeout'


@pytest.mark.parametrize('name', ['..', '%2e%2e%2fserver.json', 'notes', '2027-01-02_12-00-00x', '2020-01-01_00-00-00'])
def test_names_that_are_not_runs_are_404(tmp_path, name):
    (tmp_path / 'notes').mkdir()
    (tmp_path / 'notes' / 'run.json').write_text('{}')
    c = client(tmp_path)
    for path in (f'/api/runs/{name}', f'/api/runs/{name}/frame/0', f'/runs/{name}/video'):
        assert c.get(path).status_code == 404, path


def test_other_folders_are_not_listed(tmp_path):
    name = record(tmp_path)
    (tmp_path / 'notes').mkdir()
    (tmp_path / '2027-01-02_13-00-00').mkdir()                      # no run.json
    (tmp_path / '2027-01-02_14-00-00').write_text('not a folder')
    assert [r['name'] for r in RunStore(str(tmp_path)).list()] == [name]


def test_a_station_without_recordings_says_so():
    reply = create_app(FakeMarty()).test_client().get('/api/runs')
    assert reply.status_code == 404 and reply.get_json()['ok'] is False


def test_video_plays_every_frame_in_order_at_the_speed_it_happened(tmp_path):
    name = record(tmp_path)
    waits = []
    parts = list(RunStore(str(tmp_path)).play(name, sleep=waits.append))
    assert parts == [b'jpeg 0', b'jpeg 1', b'jpeg 2', b'jpeg 3']
    assert sum(waits) == pytest.approx(0.15)
    reply = client(tmp_path).get(f'/runs/{name}/video')
    assert reply.mimetype == 'multipart/x-mixed-replace' and reply.data.count(b'Content-Type: image/jpeg') == 4

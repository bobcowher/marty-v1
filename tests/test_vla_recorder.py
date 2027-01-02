"""vla_server.recorder: what a run leaves on disk, and that it can't hurt the run."""
import json
import os
import stat
import threading
import time

import numpy as np
import pytest

from vla_server.recorder import QUEUE_STEPS, STAMP, RunRecorder

NOON = time.mktime((2027, 1, 2, 12, 0, 0, 0, 0, -1))
DAY = 86400
RUN = {'id': 3, 'text': 'pick up the cube', 'source': 'agent', 'execute_steps': 8, 'started': NOON}


def recorder(tmp_path, now=NOON, free=1e12, **kw):
    return RunRecorder(str(tmp_path / 'runs'), now=lambda: now, free=lambda: free, **kw)


def seen(t, jpeg, joints=(1, 2, 3, 4, 5), gripper=0.5, applied=None):
    """(obs, info) as MartyEnv gives them."""
    return ({'joint_pos': np.array([*joints, gripper], dtype=np.float32)},
            {'state_t': t, 'jpeg': jpeg, 'frame_age_ms': 40.0,
             'applied_action': None if applied is None else np.array(applied, dtype=np.float32),
             'action_source': 'client' if applied else None})


def lines(folder):
    with open(os.path.join(folder, 'steps.jsonl')) as f:
        return [json.loads(line, parse_constant=pytest.fail) for line in f]


def meta(folder):
    with open(os.path.join(folder, 'run.json')) as f:
        return json.load(f)


def wait_for(path):
    deadline = time.monotonic() + 5
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.005)


def record(tmp_path, n=2, result='stopped'):
    rec = recorder(tmp_path).start(RUN, '/models/pick.pth')
    for i in range(n):
        rec.step(i, *seen(10 + i / 20, b'x'), [0.1] * 6, seen(0, b'', applied=[0.1] * 6)[1])
    rec.finish(result, n, *seen(10 + n / 20, b'x'))
    rec.join(5)
    return str(tmp_path / 'runs' / rec.name)


def test_a_step_pairs_what_the_policy_saw_with_what_it_asked(tmp_path):
    rec = recorder(tmp_path).start(RUN, '/models/pick.pth')
    first, second, last = seen(10.0, b'A'), seen(10.05, b'BB', applied=[0.5] * 6), seen(10.1, b'CCC', applied=[0.25] * 6)
    rec.step(0, *first, np.full(6, 1.0, dtype=np.float32), second[1])
    rec.step(1, *second, np.full(6, 0.25, dtype=np.float32), last[1])
    rec.finish('stopped', 2, *last)
    rec.join(5)
    folder = tmp_path / 'runs' / rec.name
    rows, frames = lines(folder), (folder / 'frames.mjpeg').read_bytes()
    assert [frames[o:o + n] for o, n in (r['frame'] for r in rows)] == [b'A', b'BB', b'CCC']
    assert [r['t'] for r in rows] == [0.0, 0.05, 0.1]
    assert rows[0]['asked'] == [1.0] * 6 and rows[0]['applied'] == [0.5] * 6 and rows[0]['driver'] == 'client'
    assert rows[0]['joints'] == [1, 2, 3, 4, 5] and rows[0]['gripper'] == 0.5
    assert rows[2]['step'] == 2 and rows[2]['asked'] is None and rows[2]['applied'] is None


def test_a_joint_without_a_reading_is_null(tmp_path):
    rec = recorder(tmp_path).start(RUN, None)
    rec.finish('stopped', 0, *seen(1.0, b'A', joints=(1, 2, float('nan'), 4, 5)))
    rec.join(5)
    assert lines(tmp_path / 'runs' / rec.name)[0]['joints'] == [1, 2, None, 4, 5]


def test_run_json_has_no_result_until_the_run_ends(tmp_path):
    rec = recorder(tmp_path).start(RUN, '/models/pick.pth')
    folder = tmp_path / 'runs' / rec.name
    assert rec.name == '2027-01-02_12-00-00'
    wait_for(folder / 'run.json')
    before = meta(folder)
    assert before['result'] is None and before['task'] == 'pick up the cube' and before['source'] == 'agent'
    assert before['model'] == '/models/pick.pth' and before['execute_steps'] == 8 and before['started'] == NOON
    rec.step(0, *seen(5.0, b'A'), [0] * 6, seen(5.5, b'B')[1])
    rec.finish('stopped', 1, *seen(5.5, b'B'))
    rec.join(5)
    after = meta(folder)
    assert (after['result'], after['steps'], after['seconds'], after['dropped']) == ('stopped', 1, 0.5, 0)


def test_a_slow_disk_drops_steps_and_counts_them(tmp_path):
    rec = recorder(tmp_path).start(RUN, None)
    gate, save = threading.Event(), rec._save
    rec._save = lambda *a: (gate.wait(10), save(*a))
    started = time.monotonic()
    for i in range(QUEUE_STEPS + 50):
        rec.step(i, *seen(i / 20, b'A'), [0] * 6, seen(0, b'')[1])
    rec.finish('done', QUEUE_STEPS + 50, *seen(99, b'Z'))
    assert time.monotonic() - started < 0.5
    gate.set()
    rec.join(5)
    folder = tmp_path / 'runs' / rec.name
    dropped = meta(folder)['dropped']
    assert dropped >= 49
    assert len(lines(folder)) + dropped == QUEUE_STEPS + 50 + 1   # + the last observation, always kept
    assert lines(folder)[-1]['asked'] is None


def test_a_write_error_ends_the_recording_only(tmp_path):
    rec = recorder(tmp_path).start(RUN, None)

    def full(*a):
        raise OSError('No space left on device')
    rec._save = full
    for i in range(5):
        rec.step(i, *seen(i, b'A'), [0] * 6, seen(0, b'')[1])
    rec.finish('done', 5, *seen(9, b'Z'))
    rec.join(5)
    assert meta(tmp_path / 'runs' / rec.name)['dropped'] == 6


def test_an_observation_it_cannot_read_does_not_raise(tmp_path):
    rec = recorder(tmp_path).start(RUN, None)
    rec.step(0, {}, {}, [0] * 6, {})
    rec.finish('error: no frames', 0, None, None)
    rec.join(5)
    folder = tmp_path / 'runs' / rec.name
    assert meta(folder)['result'] == 'error: no frames' and lines(folder) == []


def test_a_taken_name_gets_a_number(tmp_path):
    r = recorder(tmp_path)
    names = [r.start(RUN, None).name for _ in range(3)]
    assert names == ['2027-01-02_12-00-00', '2027-01-02_12-00-00-2', '2027-01-02_12-00-00-3']
    assert all(STAMP.fullmatch(n) for n in names)


def test_nothing_is_recorded_when_off(tmp_path):
    assert recorder(tmp_path, keep_days=0).start(RUN, None) is None


def test_short_of_space_there_is_no_recording(tmp_path):
    rec = recorder(tmp_path, free=19e9).start(RUN, None)
    rec.step(0, *seen(0, b'A'), [0] * 6, seen(0, b'')[1])
    rec.finish('done', 1, *seen(1, b'B'))
    rec.join(5)
    assert not rec.saved and os.listdir(tmp_path / 'runs') == []


def test_a_folder_it_cannot_make_is_no_recording(tmp_path):
    (tmp_path / 'runs').write_text('a file where the folder should be')
    rec = recorder(tmp_path).start(RUN, None)
    rec.finish('done', 1, None, None)
    rec.join(5)
    assert not rec.saved


def test_starting_never_waits_for_the_disk(tmp_path):
    gate = threading.Event()
    r = RunRecorder(str(tmp_path / 'runs'), now=lambda: NOON, free=lambda: gate.wait(10) and 1e12)
    began = time.monotonic()
    rec = r.start(RUN, None)
    rec.step(0, *seen(0, b'A'), [0] * 6, seen(0, b'')[1])
    rec.finish('done', 1, *seen(1, b'B'))
    assert time.monotonic() - began < 0.5 and rec.saved   # as far as anyone knows yet
    gate.set()
    rec.join(5)
    assert rec.saved and len(lines(tmp_path / 'runs' / rec.name)) == 2


def test_sweep_deletes_only_expired_runs(tmp_path):
    root = tmp_path / 'runs'
    for name in ('2026-12-25_11-00-00', '2026-12-27_12-00-00', 'notes', '2026-99-99_00-00-00'):
        (root / name).mkdir(parents=True)
        (root / name / 'run.json').write_text('{}')
    (root / '2026-12-01_00-00-00').write_text('a file, not a run')
    r = recorder(tmp_path)
    r.sweep()
    assert sorted(os.listdir(root)) == ['2026-12-01_00-00-00', '2026-12-27_12-00-00', '2026-99-99_00-00-00', 'notes']


def test_sweep_keeps_the_run_in_progress(tmp_path):
    clock = [NOON]
    r = RunRecorder(str(tmp_path / 'runs'), now=lambda: clock[0], free=lambda: 1e12)
    rec = r.start(RUN, None)
    wait_for(tmp_path / 'runs' / rec.name / 'run.json')
    clock[0] += 8 * DAY
    r.sweep()
    assert os.listdir(tmp_path / 'runs') == [rec.name]
    rec.finish('stopped', 0, None, None)
    rec.join(5)
    r.sweep()
    assert os.listdir(tmp_path / 'runs') == []


def test_sweep_without_a_folder_or_when_off_does_nothing(tmp_path):
    recorder(tmp_path).sweep()
    (tmp_path / 'runs' / '2020-01-01_00-00-00').mkdir(parents=True)
    recorder(tmp_path, keep_days=0).sweep()
    assert os.listdir(tmp_path / 'runs') == ['2020-01-01_00-00-00']


def test_the_station_can_read_what_was_written(tmp_path):
    before = os.umask(0o022)   # systemd's default, which marty-vla runs with
    try:
        folder = record(tmp_path)
    finally:
        os.umask(before)
    assert os.stat(folder).st_mode & (stat.S_IROTH | stat.S_IXOTH) == stat.S_IROTH | stat.S_IXOTH
    assert all(os.stat(os.path.join(folder, n)).st_mode & stat.S_IROTH for n in os.listdir(folder))
    assert sorted(os.listdir(folder)) == ['frames.mjpeg', 'run.json', 'steps.jsonl']

"""vla_server.core against a fake policy and a fake arm: no ZMQ, no torch, no marty."""

import json
import os
import threading
import time

import pytest

from vla_server.core import (GuardedEnv, RunEnded, VlaServer, list_checkpoints, read_state,
                             run_command, write_state)
from vla_server.recorder import RunRecorder

STEP_LIMIT = 50


class FakeEnv:
    def __init__(self):
        self.steps = self.resets = self.observes = 0
        self.closed = False
        self.home_error = self.observe_error = None
        self.frame_age_ms = 50.0
        self.obs_age_ms = 20.0
        self.client_name, self.state = 'vla@test', {}

    def seen(self):
        """(obs, info) after self.steps steps, as MartyEnv gives them; its JPEG says which."""
        return ({'frame': None, 'joint_pos': [float(self.steps)] * 6},
                {'state_t': self.steps / 20, 'jpeg': b'frame %d' % self.steps, 'applied_action': None,
                 'action_source': 'client', 'frame_age_ms': self.frame_age_ms,
                 'obs_age_ms': self.obs_age_ms, 'state': self.state})

    def observe(self):
        self.observes += 1
        if self.observe_error:
            raise self.observe_error
        return self.seen()

    def step(self, action):
        self.steps += 1
        obs, info = self.seen()
        return obs, 0.0, False, False, info

    def reset(self):
        self.resets += 1
        return {'frame': None}, {}

    def go_home(self, abort):
        if self.home_error:
            raise self.home_error
        reason = abort()
        if reason:
            return reason
        self.resets += 1
        return None

    def close(self):
        self.closed = True


class FakeAgent:
    """agent.rollout as marty-v1-vla's: steps until it stops itself or hits its limit."""

    def __init__(self, stop_after=None, raise_at=None, gate=None, chunk_size=8):
        self.stop_after, self.raise_at, self.gate = stop_after, raise_at, gate
        self.chunk_size, self.execute_steps = chunk_size, chunk_size
        self.prompts, self.executed = [], []

    def rollout(self, env, obs, prompt):
        self.prompts.append(prompt)
        self.executed.append(self.execute_steps)
        for t in range(STEP_LIMIT):
            if self.gate is not None:
                self.gate.wait(5)
            if self.raise_at == t:
                raise RuntimeError('CUDA out of memory')
            if self.stop_after == t:
                return obs, t
            obs, _, _, _, _ = env.step([0.0] * 6)
        return obs, None


def never():
    return None


def test_done_homes_and_reports_done():
    env, homes = FakeEnv(), []
    assert run_command(FakeAgent(stop_after=3), env, 'pick up the orange cube', never,
                       on_home=lambda: homes.append(1)) == ('done', 3)
    assert env.resets == 1 and homes == [1]


def test_step_limit_homes_and_reports_timeout():
    env = FakeEnv()
    assert run_command(FakeAgent(), env, 'x', never) == ('timeout', STEP_LIMIT)
    assert env.resets == 1


def ends_after(n, reason):
    calls = []

    def check():
        calls.append(1)
        return reason if len(calls) > n else None
    return check


def test_stop_ends_the_run_without_homing():
    env = FakeEnv()
    assert run_command(FakeAgent(), env, 'x', ends_after(3, 'stopped')) == ('stopped', 3)
    assert env.resets == 0


def test_lost_marty_ends_without_homing():
    env = FakeEnv()
    assert run_command(FakeAgent(), env, 'x', ends_after(3, 'lost marty')) == ('lost marty', 3)
    assert env.resets == 0


def test_policy_error_is_reported():
    env = FakeEnv()
    result, steps = run_command(FakeAgent(raise_at=2), env, 'x', never)
    assert result == 'error: CUDA out of memory' and steps == 2
    assert env.resets == 0


def test_guarded_env_passes_other_attributes_through():
    env = FakeEnv()
    g = GuardedEnv(env, never)
    g.close()
    assert env.closed
    with pytest.raises(RunEnded) as e:
        GuardedEnv(env, lambda: 'stopped').step([0] * 6)
    assert e.value.reason == 'stopped' and env.steps == 0


# ---- VlaServer ----------------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


@pytest.fixture
def rig():
    clock, envs = Clock(), []

    def open_env(host):
        env = FakeEnv()
        env.host = host
        envs.append(env)
        return env
    server = VlaServer(open_env, clock=clock)
    return server, clock, envs


def checkin(server, host='marty.local'):
    return server.handle({'kind': 'checkin', 'host': host})


def run(server, text='pick up the orange cube'):
    return server.handle({'kind': 'run', 'text': text, 'source': 'cli'})


def finish(server):
    server.run_thread.join(5)
    assert not server.run_thread.is_alive()


def test_checkin_marks_marty_up_and_opens_env_once(rig):
    server, clock, envs = rig
    assert checkin(server) == {'ok': True}
    clock.t += 2
    checkin(server)
    assert len(envs) == 1 and envs[0].host == 'marty.local'
    assert server.handle({'kind': 'status'})['marty'] == 'up'


def test_marty_goes_down_after_6s_without_checkin(rig):
    server, clock, _ = rig
    assert server.handle({'kind': 'status'})['marty'] == 'down'   # never checked in
    checkin(server)
    clock.t += 6.1
    assert server.handle({'kind': 'status'})['marty'] == 'down'


def test_checkin_after_down_reopens_a_fresh_env(rig):
    server, clock, envs = rig
    checkin(server)
    clock.t += 30                      # marty was switched off, then back on
    checkin(server)
    assert len(envs) == 2 and envs[0].closed and not envs[1].closed


def test_checkin_without_host_is_refused(rig):
    server, _, envs = rig
    assert server.handle({'kind': 'checkin'}) == {'ok': False, 'error': 'bad request'}
    assert envs == []


def test_run_refused_while_loading(rig):
    server, _, _ = rig
    checkin(server)
    assert run(server) == {'ok': False, 'error': 'loading'}
    assert server.handle({'kind': 'status'})['state'] == 'loading'


def test_run_refused_without_marty(rig):
    server, _, _ = rig
    server.set_agent(FakeAgent(stop_after=2), 'test.pth')
    assert run(server) == {'ok': False, 'error': 'no marty'}


def test_empty_command_is_refused(rig):
    server, _, _ = rig
    server.set_agent(FakeAgent(stop_after=2), 'test.pth')
    checkin(server)
    assert run(server, '  ') == {'ok': False, 'error': 'empty command'}


def test_run_refused_while_busy_then_done_homes(rig):
    server, _, envs = rig
    gate = threading.Event()
    server.set_agent(FakeAgent(stop_after=5, gate=gate), 'test.pth')
    checkin(server)
    assert run(server) == {'ok': True, 'id': 1}
    status = server.handle({'kind': 'status'})
    assert status['state'] == 'running' and status['run']['text'] == 'pick up the orange cube'
    assert run(server, 'something else') == {'ok': False, 'error': 'busy'}
    gate.set()
    finish(server)
    status = server.handle({'kind': 'status'})
    assert status['state'] == 'idle' and status['run'] is None
    assert status['last']['result'] == 'done' and status['last']['steps'] == 5
    assert status['last']['source'] == 'cli' and envs[0].resets == 1
    assert run(server)['id'] == 2


def test_stop_ends_a_run_without_homing(rig):
    server, _, envs = rig
    gate = threading.Event()
    server.set_agent(FakeAgent(gate=gate), 'test.pth')
    checkin(server)
    run(server)
    assert server.handle({'kind': 'stop'}) == {'ok': True}
    gate.set()
    finish(server)
    assert server.handle({'kind': 'status'})['last']['result'] == 'stopped'
    assert envs[0].resets == 0


def test_stop_does_not_carry_over_to_the_next_run(rig):
    server, _, _ = rig
    server.set_agent(FakeAgent(stop_after=3), 'test.pth')
    checkin(server)
    server.handle({'kind': 'stop'})       # while idle
    run(server)
    finish(server)
    assert server.handle({'kind': 'status'})['last']['result'] == 'done'


def test_stop_when_idle_is_ok(rig):
    server, _, _ = rig
    assert server.handle({'kind': 'stop'}) == {'ok': True}
    assert server.handle({'kind': 'stop'}) == {'ok': True}


def test_marty_lost_mid_run(rig):
    server, clock, envs = rig
    gate = threading.Event()
    server.set_agent(FakeAgent(gate=gate), 'test.pth')
    checkin(server)
    run(server)
    clock.t += 7                          # check-ins stopped: marty lost power
    gate.set()
    finish(server)
    assert server.handle({'kind': 'status'})['last']['result'] == 'lost marty'
    assert envs[0].resets == 0


def test_a_reboot_mid_run_ends_the_old_run(rig):
    server, clock, envs = rig
    gate = threading.Event()
    server.set_agent(FakeAgent(gate=gate), 'test.pth')
    checkin(server)
    run(server)
    clock.t += 30
    checkin(server)                       # back up: a fresh env, the old run must not go on
    gate.set()
    finish(server)
    assert server.handle({'kind': 'status'})['last']['result'] == 'lost marty'
    assert envs[1].steps == 0


def test_unknown_kind_is_an_error(rig):
    server, _, _ = rig
    assert server.handle({'kind': 'dance'}) == {'ok': False, 'error': 'unknown request'}
    assert server.handle({}) == {'ok': False, 'error': 'unknown request'}


# ---- review fixes (2026-12-13) -------------------------------------------------------------

def test_failure_while_homing_is_reported_and_the_server_stays_usable(rig):
    # C2: marty cut while homing used to leave the server 'busy' forever
    server, _, envs = rig
    server.set_agent(FakeAgent(stop_after=2), 'test.pth')
    checkin(server)
    envs[0].home_error = TimeoutError("marty didn't finish homing within 60 s")
    run(server)
    finish(server)
    status = server.handle({'kind': 'status'})
    assert status['state'] == 'idle'
    assert status['last']['result'].startswith('error: ') and 'homing' in status['last']['result']
    envs[0].home_error = None
    assert run(server)['ok']


def test_failure_at_run_start_is_reported_and_the_server_stays_usable(rig):
    # C2: no camera frames at run start (observe raises)
    server, _, envs = rig
    server.set_agent(FakeAgent(stop_after=2), 'test.pth')
    checkin(server)
    envs[0].observe_error = RuntimeError('no frames')
    run(server)
    finish(server)
    status = server.handle({'kind': 'status'})
    assert status['state'] == 'idle' and status['last']['result'] == 'error: no frames'


def test_stop_during_homing_ends_it():
    # I3: STOP used to say ok and let homing run on for up to 60 s
    env, homing = FakeEnv(), []
    result = run_command(FakeAgent(stop_after=2), env, 'x',
                         check=lambda: 'stopped' if homing else None,  # STOP lands as homing starts
                         on_home=lambda: homing.append(1))
    assert result == ('stopped', 2) and env.resets == 0


def test_a_frozen_camera_ends_the_run(rig):
    # I2: a dead camera service left the policy driving on a frozen frame
    env = FakeEnv()
    env.frame_age_ms = 1500
    assert run_command(FakeAgent(), env, 'x', never) == ('lost marty', 1)
    assert env.resets == 0


def test_a_frozen_state_ends_the_run():
    env = FakeEnv()
    env.obs_age_ms = 1500
    assert run_command(FakeAgent(), env, 'x', never) == ('lost marty', 1)


def test_a_check_in_that_cannot_open_an_env_is_refused(rig):
    # I1: open_env raising (e.g. a malformed host) must not escape handle()
    server, _, _ = rig

    def broken(host):
        raise RuntimeError('Invalid argument')
    server._open_env = broken
    reply = server.handle({'kind': 'checkin', 'host': 'not a host'})
    assert reply['ok'] is False and 'Invalid argument' in reply['error']
    assert server.handle({'kind': 'status'})['marty'] == 'down'


# ---- model selection (RUN tab, 2026-12-13) --------------------------------------------------

def ckpts(tmp_path, *names):
    paths = []
    for i, name in enumerate(names):
        p = tmp_path / name
        p.write_bytes(b'x' * (i + 1))
        os.utime(p, (1000 + i, 1000 + i))
        paths.append(str(p))
    return paths


def model_server(tmp_path, apply, state_file=None):
    server = VlaServer(lambda host: FakeEnv(), clock=Clock(), apply_checkpoint=apply,
                       checkpoint_dirs=[str(tmp_path)], state_file=state_file)
    server.set_agent(FakeAgent())
    return server


def settle(server):
    server.load_thread.join(5)
    assert not server.load_thread.is_alive()


def test_list_checkpoints_newest_first_pth_only(tmp_path):
    old, new = ckpts(tmp_path, 'a.pth', 'b.pth')
    (tmp_path / 'notes.txt').write_text('x')
    found = list_checkpoints([str(tmp_path), str(tmp_path / 'missing')])
    assert [c['path'] for c in found] == [new, old]
    assert found[0]['name'] == 'b.pth' and found[0]['size'] == 2


def test_state_round_trips_and_a_missing_or_broken_file_is_empty(tmp_path):
    state = str(tmp_path / 'deep' / 'server.json')
    assert read_state(state) == {}
    write_state(state, checkpoint='/x/a.pth')
    write_state(state, execute_steps=12)      # one setting never wipes another
    assert read_state(state) == {'checkpoint': '/x/a.pth', 'execute_steps': 12}
    with open(state, 'w') as f:
        f.write('[]')
    assert read_state(state) == {}


def test_a_fresh_agent_has_no_model_and_runs_are_refused(tmp_path):
    server = model_server(tmp_path, apply=lambda p: None)
    checkin(server)
    assert run(server) == {'ok': False, 'error': 'no model loaded'}
    assert server.handle({'kind': 'status'})['model'] == {'path': None, 'loading': None, 'error': None, 'chunk_size': 8}


def test_load_applies_the_checkpoint_and_remembers_it(tmp_path):
    (path,) = ckpts(tmp_path, 'a.pth')
    applied, state = [], str(tmp_path / 'server.json')
    server = model_server(tmp_path, apply=applied.append, state_file=state)
    assert server.handle({'kind': 'load', 'path': path}) == {'ok': True}
    settle(server)
    assert applied == [path]
    assert server.handle({'kind': 'status'})['model'] == {'path': path, 'loading': None, 'error': None, 'chunk_size': 8}
    assert read_state(state)['checkpoint'] == path


def test_status_says_loading_while_a_checkpoint_loads(tmp_path):
    (path,) = ckpts(tmp_path, 'a.pth')
    gate = threading.Event()
    server = model_server(tmp_path, apply=lambda p: gate.wait(5))
    server.handle({'kind': 'load', 'path': path})
    status = server.handle({'kind': 'status'})
    assert status['state'] == 'loading' and status['model']['loading'] == path
    checkin(server)
    assert run(server) == {'ok': False, 'error': 'loading'}
    assert server.handle({'kind': 'load', 'path': path}) == {'ok': False, 'error': 'busy'}
    gate.set()
    settle(server)


def test_a_failed_load_puts_the_previous_checkpoint_back(tmp_path):
    good, bad = ckpts(tmp_path, 'good.pth', 'bad.pth')
    applied = []

    def apply(p):
        applied.append(p)
        if p == bad:
            raise ValueError('trained on revision 4')
    state = str(tmp_path / 'server.json')
    server = model_server(tmp_path, apply, state_file=state)
    server.handle({'kind': 'load', 'path': good})
    settle(server)
    server.handle({'kind': 'load', 'path': bad})
    settle(server)
    assert applied == [good, bad, good]  # weights may be half-written: load the old ones again
    model = server.handle({'kind': 'status'})['model']
    assert model['path'] == good and 'trained on revision 4' in model['error']
    assert read_state(state)['checkpoint'] == good


def test_load_refuses_a_path_that_is_not_a_checkpoint(tmp_path):
    server = model_server(tmp_path, apply=lambda p: None)
    (tmp_path / 'notes.txt').write_text('x')
    for path in (str(tmp_path / 'nope.pth'), str(tmp_path / 'notes.txt'), '', None):
        assert server.handle({'kind': 'load', 'path': path}) == {'ok': False, 'error': 'no such checkpoint'}


def test_load_is_refused_during_a_run(rig, tmp_path):
    server, _, _ = rig
    (path,) = ckpts(tmp_path, 'a.pth')
    gate = threading.Event()
    server.set_agent(FakeAgent(gate=gate), 'test.pth')
    checkin(server)
    run(server)
    assert server.handle({'kind': 'load', 'path': path}) == {'ok': False, 'error': 'busy'}
    server.handle({'kind': 'stop'})
    gate.set()
    finish(server)


def test_checkpoints_request_lists_the_dirs_and_the_loaded_one(tmp_path):
    old, new = ckpts(tmp_path, 'a.pth', 'b.pth')
    server = model_server(tmp_path, apply=lambda p: None)
    reply = server.handle({'kind': 'checkpoints'})
    assert reply['ok'] and [c['path'] for c in reply['checkpoints']] == [new, old]


def set_steps(server, steps):
    return server.handle({'kind': 'settings', 'execute_steps': steps})


def test_every_run_uses_the_steps_setting_whoever_starts_it(rig):
    # It used to live in one browser's page, so voice runs never saw it (2026-12-15)
    server, _, _ = rig
    agent = FakeAgent(stop_after=2, chunk_size=32)
    server.set_agent(agent, 'test.pth')
    checkin(server)
    assert server.handle({'kind': 'status'})['execute_steps'] == 8
    assert set_steps(server, 16) == {'ok': True, 'execute_steps': 16}
    for source in ('voice', 'station'):
        assert server.handle({'kind': 'run', 'text': 'a', 'source': source})['ok']
        finish(server)
    assert agent.executed == [16, 16]
    status = server.handle({'kind': 'status'})
    assert status['execute_steps'] == 16 and status['last']['execute_steps'] == 16


def test_the_steps_setting_survives_a_restart_and_a_model_load(tmp_path):
    (path,) = ckpts(tmp_path, 'a.pth')
    state = str(tmp_path / 'server.json')
    server = model_server(tmp_path, apply=lambda p: None, state_file=state)
    server.set_agent(FakeAgent(chunk_size=32))
    set_steps(server, 20)
    server.handle({'kind': 'load', 'path': path})
    settle(server)
    again = model_server(tmp_path, apply=lambda p: None, state_file=state)
    again.set_agent(FakeAgent(chunk_size=32))
    assert again.handle({'kind': 'status'})['execute_steps'] == 20


def test_a_model_with_a_shorter_plan_caps_the_steps_without_losing_the_setting(rig):
    server, _, _ = rig
    server.set_agent(FakeAgent(chunk_size=32), 'long.pth')
    set_steps(server, 24)
    server.set_agent(FakeAgent(chunk_size=16), 'short.pth')
    assert server.handle({'kind': 'status'})['execute_steps'] == 16
    server.set_agent(FakeAgent(chunk_size=32), 'long.pth')
    assert server.handle({'kind': 'status'})['execute_steps'] == 24


@pytest.mark.parametrize('steps', [0, 33, -1, 'x', 2.5, True, None])
def test_steps_beyond_the_chunk_are_refused(rig, steps):
    server, _, _ = rig
    server.set_agent(FakeAgent(chunk_size=32), 'test.pth')
    assert set_steps(server, steps) == {'ok': False, 'error': 'steps per plan must be 1-32 for this model'}
    assert server.handle({'kind': 'status'})['execute_steps'] == 8


def test_a_broken_steps_value_on_disk_falls_back_to_8(tmp_path):
    state = str(tmp_path / 'server.json')
    write_state(state, execute_steps='lots')
    server = model_server(tmp_path, apply=lambda p: None, state_file=state)
    assert server.handle({'kind': 'status'})['execute_steps'] == 8


def test_status_says_how_long_the_loaded_model_plans(rig):
    server, _, _ = rig
    server.set_agent(FakeAgent(chunk_size=32), 'test.pth')
    assert server.handle({'kind': 'status'})['model']['chunk_size'] == 32


@pytest.mark.parametrize('state', [{'homing': True, 'control': {}},
                                   {'homing': False, 'control': {'locked_out': ['vla@test']}}])
def test_homing_ends_the_run_and_nothing_homes_again(state):
    # Someone pressed HOME: that ends the command, it doesn't pause it
    env = FakeEnv()
    env.client_name, env.state = 'vla@test', state
    assert run_command(FakeAgent(), env, 'x', never) == ('stopped: marty was sent home', 1)
    assert env.resets == 0


def test_another_client_being_locked_out_does_not_end_the_run():
    env = FakeEnv()
    env.client_name, env.state = 'vla@test', {'homing': False, 'control': {'locked_out': ['station@x']}}
    assert run_command(FakeAgent(stop_after=3), env, 'x', never) == ('done', 3)


# ---- recordings ---------------------------------------------------------------------------

def recorded_server(tmp_path, agent, env=None):
    env = env or FakeEnv()
    server = VlaServer(lambda host: env, recorder=RunRecorder(str(tmp_path / 'runs'), free=lambda: 1e12))
    server.set_agent(agent, checkpoint='/models/pick.pth')
    checkin(server)
    return server


def recording(server, tmp_path):
    """(run.json, [(step line, its frame)]) of the last run."""
    server.recorder._current.join(5)
    folder = tmp_path / 'runs' / server.handle({'kind': 'status'})['last']['recording']
    frames = (folder / 'frames.mjpeg').read_bytes()
    rows = [json.loads(line) for line in (folder / 'steps.jsonl').read_text().splitlines()]
    return json.loads((folder / 'run.json').read_text()), [(r, frames[r['frame'][0]:sum(r['frame'])]) for r in rows]


def test_every_run_is_recorded_from_its_first_observation(tmp_path):
    server = recorded_server(tmp_path, FakeAgent(stop_after=3))
    run(server)
    finish(server)
    meta, rows = recording(server, tmp_path)
    assert meta['result'] == 'done' and meta['steps'] == 3 and meta['model'] == '/models/pick.pth'
    assert [(r['step'], frame) for r, frame in rows] == [(i, b'frame %d' % i) for i in range(4)]
    assert [r['asked'] is None for r, _ in rows] == [False, False, False, True]


def test_a_stopped_run_keeps_the_frame_it_stopped_on(tmp_path):
    env = FakeEnv()
    env.frame_age_ms = 5000.0
    server = recorded_server(tmp_path, FakeAgent(), env)
    run(server)
    finish(server)
    meta, rows = recording(server, tmp_path)
    assert meta['result'] == 'lost marty'
    assert [frame for _, frame in rows] == [b'frame 0', b'frame 1']


def test_a_run_that_fails_before_any_picture_is_still_listed(tmp_path):
    env = FakeEnv()
    env.observe_error = TimeoutError('no frames')
    server = recorded_server(tmp_path, FakeAgent(), env)
    run(server)
    finish(server)
    meta, rows = recording(server, tmp_path)
    assert meta['result'] == 'error: no frames' and rows == []


def test_status_names_the_recording(tmp_path):
    gate = threading.Event()
    server = recorded_server(tmp_path, FakeAgent(stop_after=1, gate=gate))
    run(server)
    name = server.handle({'kind': 'status'})['run']['recording']
    gate.set()
    finish(server)
    server.recorder._current.join(5)
    assert name in os.listdir(tmp_path / 'runs')
    assert server.handle({'kind': 'status'})['last']['recording'] == name


def test_a_broken_recorder_does_not_stop_a_run(rig):
    server, _, envs = rig

    class Broken:
        def start(self, run, model):
            raise RuntimeError('broken')
    server.recorder = Broken()
    server.set_agent(FakeAgent(stop_after=2), checkpoint='/models/pick.pth')
    checkin(server)
    run(server)
    finish(server)
    last = server.handle({'kind': 'status'})['last']
    assert (last['result'], last['recording']) == ('done', None)


def test_runs_without_a_recorder_say_so(rig):
    server, _, _ = rig
    server.set_agent(FakeAgent(stop_after=2), checkpoint='/models/pick.pth')
    checkin(server)
    run(server)
    finish(server)
    assert server.handle({'kind': 'status'})['last']['recording'] is None


def test_a_slow_disk_does_not_hold_up_the_server_or_the_run(tmp_path):
    gate = threading.Event()
    server = recorded_server(tmp_path, FakeAgent(stop_after=3))
    server.recorder = RunRecorder(str(tmp_path / 'runs'), free=lambda: gate.wait(10) and 1e12)
    began = time.monotonic()
    run(server)
    finish(server)
    assert server.handle({'kind': 'status'})['last']['result'] == 'done' and time.monotonic() - began < 1
    gate.set()
    assert len(recording(server, tmp_path)[1]) == 4


def test_a_run_that_could_not_be_recorded_says_so(tmp_path):
    server = recorded_server(tmp_path, FakeAgent(stop_after=1))
    server.recorder = RunRecorder(str(tmp_path / 'runs'), free=lambda: 0)
    run(server)
    finish(server)
    server.recorder._current.join(5)
    last = server.handle({'kind': 'status'})['last']
    assert last['result'] == 'done' and last['recording'] is None
    json.dumps(last)   # it goes over the wire

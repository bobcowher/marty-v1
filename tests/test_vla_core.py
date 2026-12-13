"""vla_server.core against a fake policy and a fake arm: no ZMQ, no torch, no marty."""

import pytest

import threading

from vla_server.core import GuardedEnv, RunEnded, VlaServer, run_command

STEP_LIMIT = 50


class FakeEnv:
    def __init__(self):
        self.steps = self.resets = self.observes = 0
        self.closed = False
        self.home_error = self.observe_error = None
        self.frame_age_ms = 50.0
        self.obs_age_ms = 20.0

    def observe(self):
        self.observes += 1
        if self.observe_error:
            raise self.observe_error
        return {'frame': None}, {}

    def step(self, action):
        self.steps += 1
        return {'frame': None}, 0.0, False, False, {'frame_age_ms': self.frame_age_ms,
                                                    'obs_age_ms': self.obs_age_ms}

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

    def __init__(self, stop_after=None, raise_at=None, gate=None):
        self.stop_after, self.raise_at, self.gate = stop_after, raise_at, gate
        self.prompts = []

    def rollout(self, env, obs, prompt):
        self.prompts.append(prompt)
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
    server.agent = FakeAgent(stop_after=2)
    assert run(server) == {'ok': False, 'error': 'no marty'}


def test_empty_command_is_refused(rig):
    server, _, _ = rig
    server.agent = FakeAgent(stop_after=2)
    checkin(server)
    assert run(server, '  ') == {'ok': False, 'error': 'empty command'}


def test_run_refused_while_busy_then_done_homes(rig):
    server, _, envs = rig
    gate = threading.Event()
    server.agent = FakeAgent(stop_after=5, gate=gate)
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
    server.agent = FakeAgent(gate=gate)
    checkin(server)
    run(server)
    assert server.handle({'kind': 'stop'}) == {'ok': True}
    gate.set()
    finish(server)
    assert server.handle({'kind': 'status'})['last']['result'] == 'stopped'
    assert envs[0].resets == 0


def test_stop_does_not_carry_over_to_the_next_run(rig):
    server, _, _ = rig
    server.agent = FakeAgent(stop_after=3)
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
    server.agent = FakeAgent(gate=gate)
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
    server.agent = FakeAgent(gate=gate)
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
    server.agent = FakeAgent(stop_after=2)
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
    server.agent = FakeAgent(stop_after=2)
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

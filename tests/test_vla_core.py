"""vla_server.core against a fake policy and a fake arm: no ZMQ, no torch, no marty."""

import pytest

from vla_server.core import GuardedEnv, RunEnded, run_command

STEP_LIMIT = 50


class FakeEnv:
    def __init__(self):
        self.steps = self.resets = self.observes = 0
        self.closed = False

    def observe(self):
        self.observes += 1
        return {'frame': None}, {}

    def step(self, action):
        self.steps += 1
        return {'frame': None}, 0.0, False, False, {}

    def reset(self):
        self.resets += 1
        return {'frame': None}, {}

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

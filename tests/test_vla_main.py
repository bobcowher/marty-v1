import sys
from types import SimpleNamespace

import numpy as np
import pytest

from vla_server.__main__ import AgentSwitcher, build_agent, chunk_size_of, sweep_loop


def fake_agent_module(tmp_path, monkeypatch):
    (tmp_path / 'agent.py').write_text(
        "class Agent:\n"
        "    def __init__(self, **kw):\n"
        "        self.kw = kw\n")
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.delitem(sys.modules, 'agent', raising=False)


def test_agent_runs_whole_chunks_as_play_py_does(tmp_path, monkeypatch):
    # play.py runs all 8 steps of each 8-step chunk; Agent's own default is 4 (dithers on the arm)
    fake_agent_module(tmp_path, monkeypatch)
    agent = build_agent(str(tmp_path))
    sys.modules.pop('agent', None)
    assert agent.kw['eval'] is True
    assert agent.kw['chunk_size'] == 8 and agent.kw['execute_steps'] == 8


def test_a_chunk_32_agent_still_replans_every_8_steps(tmp_path, monkeypatch):
    fake_agent_module(tmp_path, monkeypatch)
    agent = build_agent(str(tmp_path), chunk_size=32)
    sys.modules.pop('agent', None)
    assert agent.kw['chunk_size'] == 32 and agent.kw['execute_steps'] == 8


def checkpoint(outputs):
    return {'trainable': {'lm_head.output.bias': np.zeros(outputs)}}


def test_chunk_size_comes_from_the_action_head():
    assert chunk_size_of(checkpoint(48)) == 8      # 6 actions x 8 steps (runs up to 12)
    assert chunk_size_of(checkpoint(192)) == 32    # chunk32 (runs 13, 14)


def test_a_head_that_is_not_whole_steps_is_refused():
    with pytest.raises(ValueError):
        chunk_size_of(checkpoint(50))


class Rig:
    def __init__(self, chunks):
        self.chunks = chunks       # path -> chunk size its checkpoint was trained with
        self.built, self.loaded = [], []
        self.server = SimpleNamespace(agent=None)
        self.switch = AgentSwitcher(self.server, build=self.build, read=lambda p: checkpoint(6 * self.chunks[p]))

    def build(self, chunk):
        self.built.append(chunk)
        agent = SimpleNamespace(chunk_size=chunk)
        agent.vlm = SimpleNamespace(load_the_model=lambda p: self.loaded.append((chunk, p)))
        return agent


def test_same_chunk_size_loads_into_the_agent_it_has():
    rig = Rig({'a.pth': 8, 'b.pth': 8})
    rig.switch('a.pth')
    rig.switch('b.pth')
    assert rig.built == [8] and rig.loaded == [(8, 'a.pth'), (8, 'b.pth')]


def test_another_chunk_size_rebuilds_the_agent_first():
    rig = Rig({'a.pth': 8, 'c.pth': 32})
    rig.switch('a.pth')
    rig.switch('c.pth')
    assert rig.built == [8, 32] and rig.loaded[-1] == (32, 'c.pth')
    assert rig.server.agent.chunk_size == 32


def test_a_checkpoint_that_fails_to_load_leaves_the_old_agent_in_place():
    rig = Rig({'a.pth': 8, 'c.pth': 32})
    rig.switch('a.pth')
    old = rig.server.agent

    def broken(chunk):
        agent = Rig.build(rig, chunk)
        agent.vlm.load_the_model = lambda p: (_ for _ in ()).throw(RuntimeError('bad weights'))
        return agent
    rig.switch.build = broken
    with pytest.raises(RuntimeError):
        rig.switch('c.pth')
    assert rig.server.agent is old


def test_old_recordings_are_cleared_at_start_and_every_hour_whatever_fails():
    calls, sleeps = [], []

    class Recorder:
        def sweep(self):
            calls.append(1)
            if len(calls) == 1:
                raise OSError('unreadable')

    def sleep(s):
        sleeps.append(s)
        if len(sleeps) == 2:
            raise SystemExit
    with pytest.raises(SystemExit):
        sweep_loop(Recorder(), sleep)
    assert len(calls) == 2 and sleeps == [3600.0, 3600.0]

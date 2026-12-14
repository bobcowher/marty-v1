import sys

from vla_server.__main__ import build_agent


def test_agent_runs_whole_chunks_as_play_py_does(tmp_path, monkeypatch):
    # play.py runs all 8 steps of each 8-step chunk; Agent's own default is 4 (dithers on the arm)
    (tmp_path / 'agent.py').write_text(
        "class Agent:\n"
        "    def __init__(self, **kw):\n"
        "        self.kw = kw\n")
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.delitem(sys.modules, 'agent', raising=False)
    agent = build_agent(str(tmp_path))
    sys.modules.pop('agent', None)
    assert agent.kw['eval'] is True
    assert agent.kw['chunk_size'] == 8 and agent.kw['execute_steps'] == 8

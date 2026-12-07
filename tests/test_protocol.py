import math
import subprocess
import sys

import pytest

from marty_gym import protocol
from marty_gym.protocol import action_msg, hello_msg, home_msg, parse, session_msg


def test_builders_round_trip_through_parse():
    msgs = [action_msg('a', 1, [0.5, 0, 0, 0, 0, -1]), hello_msg('a', 2, {'episode': 3}),
            session_msg('a', 3, 'start'), home_msg('a', 4)]
    assert [m['kind'] for m in msgs] == ['action', 'hello', 'session', 'home']
    for m in msgs:
        assert m['v'] == protocol.PROTOCOL_VERSION == 2
        assert parse(m) == m


def valid_action(**over):
    m = action_msg('a', 1, [0, 0, 0, 0, 0, 0])
    m.update(over)
    return m


@pytest.mark.parametrize('msg', [
    [],
    valid_action(v=protocol.PROTOCOL_VERSION + 1),
    {k: v for k, v in valid_action().items() if k != 'client'},
    valid_action(client=''),
    valid_action(kind='fly'),
    valid_action(action=[0, 0, 0, 0, 0]),
    valid_action(action=[1.5, 0, 0, 0, 0, 0]),
    valid_action(action=[math.nan, 0, 0, 0, 0, 0]),
    valid_action(action=['x', 0, 0, 0, 0, 0]),
    session_msg('a', 1, 'explode'),
    {**hello_msg('a', 1), 'status': 'x'},
])
def test_parse_rejects(msg):
    with pytest.raises(ValueError):
        parse(msg)


def test_marty_gym_import_does_not_pull_gymnasium_or_pygame():
    code = ("import marty_gym, marty_gym.teleop, marty_gym.protocol, sys; "
            "assert 'gymnasium' not in sys.modules and 'pygame' not in sys.modules, "
            "[m for m in sys.modules if m.startswith(('gymnasium', 'pygame'))]")
    r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr

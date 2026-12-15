import json
import time

import numpy as np
import pytest
import zmq

from core.control_link import ControlLink, arbitrate
from marty_gym.protocol import PROTOCOL_VERSION, action_msg, hello_msg, home_msg, session_msg

MOVE = [0.5, 0, 0, 0, 0, 0]
ZERO = [0, 0, 0, 0, 0, 0]


@pytest.fixture
def rig():
    now = [100.0]
    link = ControlLink(port=0, clock=lambda: now[0])
    push = zmq.Context.instance().socket(zmq.PUSH)
    push.setsockopt(zmq.LINGER, 0)
    push.connect(link.addr)

    def send(msg, raw=False):
        push.send(msg if raw else json.dumps(msg).encode())
        time.sleep(0.02)  # let it cross the socket
        return link.poll()

    yield link, send, now
    push.close(0)
    link.close()


def test_first_action_claims_control_and_others_are_ignored(rig):
    link, send, now = rig
    send(action_msg('A', 1, MOVE))
    send(action_msg('B', 1, [0, 0.3, 0, 0, 0, 0]))
    assert list(link.client_action()) == MOVE
    assert link.state()['client'] == 'A'


def test_action_held_250ms_then_dropped(rig):
    # Covers a VLA re-plan on the 3060 (predict median 113 ms, p95 146 ms) without stopping
    link, send, now = rig
    send(action_msg('A', 1, MOVE))
    now[0] += 0.24
    assert link.client_action() is not None
    now[0] += 0.02
    assert link.client_action() is None


def test_hold_expiry_mid_motion_counts_a_link_stop(rig):
    link, send, now = rig
    send(action_msg('A', 1, MOVE))
    now[0] += 0.26
    assert link.client_action() is None
    assert link.pop_link_stop() is True
    assert link.pop_link_stop() is False
    assert link.state()['link_stops'] == 1


def test_zero_action_expiring_is_not_a_link_stop(rig):
    link, send, now = rig
    send(action_msg('A', 1, ZERO))
    now[0] += 0.26
    assert link.client_action() is None
    assert link.pop_link_stop() is False


def test_control_released_after_1s_silence(rig):
    link, send, now = rig
    send(action_msg('A', 1, MOVE))
    now[0] += 1.01
    send(action_msg('B', 1, [0, 0.3, 0, 0, 0, 0]))
    assert link.state()['client'] == 'B'
    assert list(link.client_action()) == [0, 0.3, 0, 0, 0, 0]


def test_bad_messages_are_ignored(rig):
    link, send, now = rig
    bad = action_msg('A', 1, MOVE)
    bad['v'] = PROTOCOL_VERSION + 1
    assert send(bad) == []
    assert send(b'junk', raw=True) == []
    assert send({**action_msg('A', 1, MOVE), 'action': [0] * 7}) == []
    assert link.client_action() is None
    assert link.clients() == []


def test_session_and_home_messages_are_returned(rig):
    link, send, now = rig
    got = send(session_msg('A', 1, 'start'))
    got += send(home_msg('A', 2))
    assert [(m['kind'], m['client']) for m in got] == [('session', 'A'), ('home', 'A')]
    assert got[0]['command'] == 'start'


def test_clients_listed_for_2s_with_status(rig):
    link, send, now = rig
    send(hello_msg('R', 1, {'episode': 3}))
    assert link.clients() == [{'name': 'R', 'age_ms': 0.0, 'status': {'episode': 3}}]
    assert link.alive('R')
    now[0] += 0.9              # a Wi-Fi blip mustn't stop a client's homing (2026-12-07)
    assert link.alive('R')
    now[0] += 0.2
    assert not link.alive('R')
    now[0] += 0.91
    assert link.clients() == []


def test_gripper_required_unless_a_client_says_no_gripper(rig):
    link, send, now = rig
    assert link.gripper_required()
    send(hello_msg('R', 1, {'no_gripper': True}))
    assert not link.gripper_required()


PAD = np.array(MOVE)
CLIENT = np.array([0, 0.3, 0, 0, 0, 0])


def test_robot_pad_beats_client():
    source, action = arbitrate(PAD, False, False, CLIENT)
    assert source == 'pad' and action is PAD


def test_homing_and_calibration_beat_client():
    assert arbitrate(None, True, False, CLIENT) == ('homing', None)
    assert arbitrate(None, False, True, CLIENT) == ('calibration', None)


def test_client_used_when_nothing_else():
    source, action = arbitrate(None, False, False, CLIENT)
    assert source == 'client' and action is CLIENT
    assert arbitrate(None, False, False, None) == (None, None)


def test_hellos_alone_do_not_keep_control(rig):
    # An idle station keeps saying hello; that must not hold the arm (review C1, 2026-12-13)
    link, send, now = rig
    send(action_msg('station', 1, MOVE))
    for _ in range(3):
        now[0] += 0.5
        send(hello_msg('station', 2))
    send(action_msg('vla', 1, [0, 0.3, 0, 0, 0, 0]))
    assert link.state()['client'] == 'vla'


def test_actions_keep_control_against_another_client(rig):
    link, send, now = rig
    send(action_msg('A', 1, MOVE))
    now[0] += 0.5
    send(action_msg('A', 2, MOVE))
    now[0] += 0.9
    send(action_msg('B', 1, [0, 0.3, 0, 0, 0, 0]))
    assert link.state()['client'] == 'A'


# ---- homing locks out whoever was driving -------------------------------------------------------
# HOME on the robot homed it mid-run, then the policy, still sending, took the arm back (2026-12-15)

def test_homing_locks_out_a_client_that_keeps_sending(rig):
    link, send, now = rig
    send(action_msg('vla', 1, MOVE))
    link.lock_out()
    assert link.client_action() is None
    for seq in range(2, 40):                 # 20 Hz, long after the homing is over
        now[0] += 0.05
        send(action_msg('vla', seq, MOVE))
        assert link.client_action() is None
    assert link.state()['locked_out'] == ['vla'] and link.state()['client'] is None
    assert link.pop_link_stop() is False     # not a network fault, and no stop mid-homing


def test_a_locked_out_client_may_drive_again_after_a_second_of_quiet(rig):
    link, send, now = rig
    send(action_msg('vla', 1, MOVE))
    link.lock_out()
    now[0] += 0.9
    send(action_msg('vla', 2, MOVE))         # not quiet long enough: the second starts over
    now[0] += 0.9
    send(hello_msg('vla', 3))                   # hellos aren't driving
    assert link.client_action() is None
    now[0] += 0.2
    assert link.state()['locked_out'] == []
    send(action_msg('vla', 4, MOVE))
    assert list(link.client_action()) == MOVE


def test_lock_out_covers_a_client_waiting_its_turn_but_not_the_one_that_asked_to_home(rig):
    link, send, now = rig
    send(action_msg('station', 1, MOVE))
    send(action_msg('vla', 1, MOVE))         # ignored: the station is driving, but it is sending
    link.lock_out(keep='station')
    assert link.state()['locked_out'] == ['vla']
    assert list(link.client_action()) == MOVE


def test_main_locks_clients_out_on_every_loop_it_is_homing():
    import ast
    import os
    tree = ast.parse(open(os.path.join(os.path.dirname(__file__), '..', 'main.py')).read())
    loop = next(n for n in tree.body if isinstance(n, ast.While))
    lines = [ast.unparse(n) for n in loop.body]
    lock = lines.index('if homing:\n    link.lock_out(keep=home_requester)')
    polled = next(i for i, l in enumerate(lines) if 'link.poll()' in l)
    arbitrated = next(i for i, l in enumerate(lines) if 'arbitrate(' in l)
    assert polled < lock < arbitrated

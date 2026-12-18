"""The station's relay: lab programs reach marty through the station's one connection."""
import json
import socket
import time

import zmq

from marty_client import Marty
from marty_client.marty import NOT_RESPONDING
from station.relay import MartyRelay
from test_marty_client import Rep
from test_marty_env import FakeRobot

ZERO_PORTS = {'state': 0, 'command': 0, 'camera': 0, 'control': 0}


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Rig:
    """A fake main.py, the station's Marty on it, the relay, and a lab client on the relay."""

    def __init__(self, rep_delay_s=0.0, robot_control_port=None):
        self.robot = FakeRobot()
        self.rep = Rep(delay_s=rep_delay_s)
        self.station = Marty('127.0.0.1', client_name='station@test', state_port=self.robot.state_port,
                             control_port=self.robot.control_port, camera_port=self.robot.camera_port,
                             command_port=self.rep.port)
        self.relay = MartyRelay(self.station, '127.0.0.1', ports=dict(ZERO_PORTS),
                                robot_control_port=robot_control_port or self.robot.control_port)
        self.relay.start()
        p = self.relay.ports
        self.lab = Marty('127.0.0.1', client_name='vla@test', state_port=p['state'], control_port=p['control'],
                         camera_port=p['camera'], command_port=p['command'])

    def close(self):
        self.lab.close()
        self.relay.close()
        self.station.close()
        self.rep.close()
        self.robot.close()


def test_states_reach_a_lab_client_verbatim():
    rig = Rig()
    try:
        rig.robot.update(control={'client': 'vla@test', 'age_ms': 3.0, 'link_stops': 0})
        state, _ = rig.lab.wait_state(0, 3.0)
        state, _ = rig.lab.wait_state(rig.lab.state_seq, 3.0)  # one sent after the update
        with rig.robot.lock:
            expected = json.loads(json.dumps(rig.robot.state))
        assert {k: v for k, v in state.items() if k != 't'} == {k: v for k, v in expected.items() if k != 't'}
        assert state['control']['client'] == 'vla@test'   # names pass through: link_ok works
    finally:
        rig.close()


def test_frames_reach_a_lab_client():
    rig = Rig()
    try:
        frame = rig.lab.wait_frame(None, 3.0)
        assert frame is not None and frame.jpeg == rig.robot.jpeg and frame.width == 640
    finally:
        rig.close()


def test_actions_reach_marty_raw_with_the_clients_name():
    rig = Rig()
    try:
        time.sleep(0.3)  # connections up
        rig.lab.send([0.1] * 6)
        end = time.monotonic() + 2.0
        while time.monotonic() < end and not any(m['kind'] == 'action' for m in rig.robot.received):
            time.sleep(0.02)
        actions = [m for m in rig.robot.received if m['kind'] == 'action']
        assert actions and actions[0]['client'] == 'vla@test' and actions[0]['action'] == [0.1] * 6
    finally:
        rig.close()


def test_commands_round_trip():
    rig = Rig()
    try:
        assert rig.lab.command({'cmd': 'ping'}, timeout_s=3.0) == {'ok': True, 'echo': {'cmd': 'ping'}}
    finally:
        rig.close()


def test_an_unanswered_command_says_not_responding_then_the_next_works():
    rig = Rig(rep_delay_s=1.5)   # marty slower than the relay's 1 s wait
    try:
        assert rig.lab.command({'cmd': 'slow'}, timeout_s=3.0) == NOT_RESPONDING
        rig.rep.delay_s = 0.0
        time.sleep(1.0)  # the slow reply drains
        assert rig.lab.command({'cmd': 'ping'}, timeout_s=3.0) == {'ok': True, 'echo': {'cmd': 'ping'}}
    finally:
        rig.close()


def test_nothing_queues_while_marty_is_unreachable():
    port = free_port()
    rig = Rig(robot_control_port=port)
    try:
        time.sleep(0.3)
        for _ in range(20):
            rig.lab.send([0.5] * 6)
        time.sleep(0.3)
        late = zmq.Context().socket(zmq.PULL)
        late.bind(f'tcp://127.0.0.1:{port}')     # marty comes back
        try:
            assert not late.poll(500), 'a stale action reached marty'
        finally:
            late.close(0)
    finally:
        rig.close()


def test_nothing_is_published_before_marty_speaks():
    silent = Marty('127.0.0.1', client_name='station@test', state_port=free_port(), control_port=free_port(),
                   camera_port=free_port(), command_port=free_port())
    relay = MartyRelay(silent, '127.0.0.1', ports=dict(ZERO_PORTS), robot_control_port=free_port())
    relay.start()
    p = relay.ports
    lab = Marty('127.0.0.1', client_name='vla@test', state_port=p['state'], control_port=p['control'],
                camera_port=p['camera'], command_port=p['command'])
    try:
        assert lab.wait_state(0, 0.3) == (None, 0)
        assert lab.wait_frame(None, 0.3) is None
    finally:
        lab.close()
        relay.close()
        silent.close()


def test_the_relay_has_its_own_zmq_context():
    # marty's sockets share zmq.Context.instance(); its I/O thread stalls on name lookups
    # while marty is off, and the VLA inbox on it once stopped answering (2026-12-14)
    rig = Rig()
    try:
        assert rig.relay.context is not zmq.Context.instance()
    finally:
        rig.close()

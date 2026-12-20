import threading
import time

import numpy as np
import zmq

from marty_client import Marty
from marty_client.marty import zmq_request
from marty_gym.env import MartyEnv
from test_marty_env import NAME, FakeRobot


def connect(robot, command_port=1):
    return Marty('127.0.0.1', client_name=NAME, state_port=robot.state_port, control_port=robot.control_port,
                 camera_port=robot.camera_port, command_port=command_port)


class Rep:
    """main.py's command port: answers each command with {'ok': True, 'echo': cmd}."""

    def __init__(self, delay_s=0.0):
        self.sock = zmq.Context.instance().socket(zmq.REP)
        self.port = self.sock.bind_to_random_port('tcp://127.0.0.1')
        self.delay_s = delay_s
        self.stop = threading.Event()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while not self.stop.is_set():
            if self.sock.poll(50):
                cmd = self.sock.recv_json()
                time.sleep(self.delay_s)
                self.sock.send_json({'ok': True, 'echo': cmd})

    def close(self):
        self.stop.set()
        time.sleep(0.1)
        self.sock.close(0)


def test_command_round_trip():
    robot, rep = FakeRobot(), Rep()
    m = connect(robot, rep.port)
    try:
        assert m.command({'cmd': 'cancel'}) == {'ok': True, 'echo': {'cmd': 'cancel'}}
    finally:
        m.close(); rep.close(); robot.close()


def test_command_times_out_then_next_command_works():
    robot, rep = FakeRobot(), Rep(delay_s=0.5)
    m = connect(robot, rep.port)
    try:
        r = m.command({'cmd': 'slow'}, timeout_s=0.1)
        assert r == {'ok': False, 'error': 'main.py not responding'}
        rep.delay_s = 0.0
        time.sleep(0.6)
        assert m.command({'cmd': 'cancel'})['ok']
    finally:
        m.close(); rep.close(); robot.close()


def test_two_consumers_both_get_new_frames():
    robot = FakeRobot()
    m = connect(robot)
    try:
        a = m.wait_frame(None, 2.0)
        b = m.wait_frame(None, 2.0)
        assert a is not None and b is not None
        assert m.wait_frame(a, 2.0) is not a      # the viewer moves on...
        obs = m.observe()                          # ...and the recorder still gets a frame
        assert obs.frame.shape == (360, 640, 3)
        assert m.latest_frame() is not None and m.frame_rate() > 0 and m.frame_age_s() < 1
    finally:
        m.close(); robot.close()


def test_wait_state_returns_newer_state():
    robot = FakeRobot()
    m = connect(robot)
    try:
        state, seq = m.wait_state(0, 2.0)
        assert state is not None and seq > 0
        state2, seq2 = m.wait_state(seq, 2.0)
        assert seq2 > seq
        assert m.state_seq >= seq2
    finally:
        m.close(); robot.close()


def test_act_sends_without_waiting():
    robot = FakeRobot()
    env = MartyEnv(connect(robot))
    try:
        start = time.monotonic()
        env.act([0.5, 0, 0, 0, 0, 0])
        assert time.monotonic() - start < 0.02
        time.sleep(0.1)
        assert robot.kinds('action')[-1]['action'][0] == 0.5
    finally:
        env.close(); robot.close()


def test_default_client_name_is_unique_per_process():
    # Two clients on one machine with the same name look like one client to main.py, which
    # then interleaves their actions. The pid keeps them apart.
    import os
    import socket
    m = Marty('127.0.0.1', state_port=1, control_port=1, camera_port=1, command_port=1)
    s = Marty('127.0.0.1', role='station', state_port=1, control_port=1, camera_port=1, command_port=1)
    try:
        assert m.client_name == f"env@{socket.gethostname()}:{os.getpid()}"
        assert s.client_name == f"station@{socket.gethostname()}:{os.getpid()}"
    finally:
        m.close()
        s.close()


def test_a_request_is_not_held_up_by_a_host_that_does_not_resolve():
    # With marty off, zmq's one I/O thread per context spends 5 s a try looking up
    # marty.local; requests to lab shared it and timed out (station on lab, 2026-12-15).
    server = zmq.Context()
    rep = server.socket(zmq.REP)
    port = rep.bind_to_random_port('tcp://127.0.0.1')

    def answer():
        if rep.poll(8000):
            rep.recv()
            rep.send_json({'ok': True})
    t = threading.Thread(target=answer, daemon=True)
    t.start()
    late = {'ok': False}
    try:
        zmq_request('tcp://nosuchhost.local:5557', {}, 0.1, late)   # a command to marty
        assert zmq_request(f'tcp://127.0.0.1:{port}', {}, 2.0, late) == {'ok': True}
    finally:
        t.join(9)
        rep.close(0)


def test_a_new_connection_never_reuses_a_seq():
    robot = FakeRobot()
    seqs = []
    for _ in range(2):
        m = connect(robot)
        seqs.append(m.request_pose('forward'))
        time.sleep(0.01)
        m.close()
    robot.close()
    assert seqs[1] > seqs[0] > 1

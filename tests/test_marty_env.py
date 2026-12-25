import io
import json
import math
import threading
import time

import numpy as np
import pytest
import zmq

from marty_gym import protocol
from PIL import Image

from marty_gym import make_env
from marty_gym.camera import Frame, encode

NAME = 'test-env'


def jpeg_640x360():
    buf = io.BytesIO()
    Image.new('RGB', (640, 360), (200, 30, 10)).save(buf, 'JPEG')
    return buf.getvalue()


class FakeRobot:
    """main.py and the camera service as a client sees them."""

    def __init__(self):
        ctx = zmq.Context.instance()
        self.pub = ctx.socket(zmq.PUB)
        self.state_port = self.pub.bind_to_random_port('tcp://127.0.0.1')
        self.pull = ctx.socket(zmq.PULL)
        self.control_port = self.pull.bind_to_random_port('tcp://127.0.0.1')
        self.cam = ctx.socket(zmq.PUB)
        self.camera_port = self.cam.bind_to_random_port('tcp://127.0.0.1')
        self.received = []
        self.answer_home = True
        self.lock = threading.Lock()
        self.state = {
            'protocol': protocol.PROTOCOL_VERSION, 'joint_pos': [1, 2, 3, 4, 5],
            'gripper': {'position': 550, 'homed': True, 'open': 100, 'closed': 1000},
            'control': {'client': NAME, 'age_ms': 5.0, 'link_stops': 0}, 'clients': [],
            'session': {'task': '', 'phase': 'idle', 'episode': 0, 'event_seq': 0,
                        'last_event': None, 'fumble': False},
            'action': None, 'action_source': None, 'homes_completed': 0, 'homing': False,
            'zeros': [1, 2, 3, 4, 5], 'limits': [None] * 5,
        }
        self.jpeg = jpeg_640x360()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def update(self, **kw):
        with self.lock:
            self.state.update(kw)

    def run(self):
        seq = 0
        while not self.stop.is_set():
            while self.pull.poll(0):
                msg = json.loads(self.pull.recv())
                self.received.append(msg)
                if msg['kind'] == 'home' and self.answer_home:
                    with self.lock:
                        self.state['homes_completed'] += 1
            with self.lock:
                self.pub.send_json({**self.state, 't': time.monotonic()})
            seq += 1
            self.cam.send_multipart(encode(Frame(seq, time.monotonic(), 640, 360, self.jpeg)))
            time.sleep(0.01)

    def kinds(self, kind):
        return [m for m in self.received if m['kind'] == kind]

    def close(self):
        self.stop.set()
        self.thread.join()
        for s in (self.pub, self.pull, self.cam):
            s.close(0)


@pytest.fixture
def robot():
    r = FakeRobot()
    yield r
    r.close()


@pytest.fixture
def env(robot):
    e = make_env('live', host='127.0.0.1', client_name=NAME, state_port=robot.state_port,
                 control_port=robot.control_port, camera_port=robot.camera_port, home_timeout_s=2)
    yield e
    e.close()


def test_step_sends_action_and_returns_obs(env, robot):
    env.reset()
    obs, reward, terminated, truncated, info = env.step(np.array([0.5, 0, 0, 0, 0, 0]))
    assert robot.kinds('action')[-1]['action'] == [0.5, 0, 0, 0, 0, 0]
    assert obs['joint_pos'] == pytest.approx([1, 2, 3, 4, 5, 0.5])
    assert obs['camera_scene'].shape == (360, 640, 3) and obs['camera_scene'].dtype == np.uint8
    assert env.observation_space.contains({**obs, 'joint_pos': obs['joint_pos']})
    assert (reward, terminated, truncated) == (0.0, False, False)
    for key in ('state_t', 'frame_t', 'client_t', 'frame_age_ms', 'obs_age_ms', 'action_source',
                'applied_action', 'session', 'control', 'link_ok'):
        assert key in info
    assert info['link_ok'] is True
    decoded = np.asarray(Image.open(io.BytesIO(info['jpeg'])).convert('RGB'))
    assert np.array_equal(decoded, obs['camera_scene'])


def test_step_paces_to_20hz(env):
    env.reset()
    start = time.monotonic()
    for _ in range(10):
        env.step(np.zeros(6))
    assert 0.45 <= time.monotonic() - start <= 0.7


def test_reset_returns_when_home_count_rises(env, robot):
    start = time.monotonic()
    obs, info = env.reset()
    assert time.monotonic() - start < 1.0
    assert len(robot.kinds('home')) == 1
    assert obs['joint_vel'] == pytest.approx(np.zeros(6))


def test_reset_keeps_saying_hello_while_waiting(env, robot):
    robot.answer_home = False
    threading.Timer(0.5, lambda: robot.update(homes_completed=1)).start()
    env.reset()
    assert len(robot.kinds('hello')) >= 3


def test_reset_times_out(env, robot):
    robot.answer_home = False
    env.unwrapped.home_timeout_s = 0.3
    with pytest.raises(TimeoutError):
        env.reset()


def test_link_ok_false_after_link_stop(env, robot):
    env.reset()
    env.step(np.zeros(6))
    robot.update(control={'client': NAME, 'age_ms': 5.0, 'link_stops': 1})
    time.sleep(0.05)
    assert env.step(np.zeros(6))[4]['link_ok'] is False
    assert env.step(np.zeros(6))[4]['link_ok'] is True
    robot.update(control={'client': 'someone-else', 'age_ms': 5.0, 'link_stops': 1})
    time.sleep(0.05)
    assert env.step(np.zeros(6))[4]['link_ok'] is False


def test_unknown_gripper_and_missing_joint_are_nan(env, robot):
    robot.update(gripper=None, joint_pos=[None, 2, 3, 4, 5])
    time.sleep(0.05)
    obs, _ = env.observe()
    assert math.isnan(obs['joint_pos'][0]) and math.isnan(obs['joint_pos'][5])


def test_joint_vel_from_state_times(env, robot):
    env.reset()
    robot.update(joint_pos=[11, 2, 3, 4, 5])
    time.sleep(0.05)
    obs = env.step(np.zeros(6))[0]
    assert obs['joint_vel'][0] > 50  # 10 degrees in well under a second
    assert obs['joint_vel'][1] == pytest.approx(0)


def test_protocol_mismatch_refused(env, robot):
    robot.update(protocol=protocol.PROTOCOL_VERSION + 1)
    time.sleep(0.05)
    with pytest.raises(RuntimeError):
        env.observe()


def test_sim_backend_says_why():
    with pytest.raises(NotImplementedError, match='URDF'):
        make_env('sim', model='x.xml')


def test_unknown_backend():
    with pytest.raises(ValueError):
        make_env('quantum')


def test_actions_sent_while_main_py_is_down_are_not_delivered_later():
    from marty_gym.live import LiveBackend
    probe = zmq.Context.instance().socket(zmq.PULL)
    port = probe.bind_to_random_port('tcp://127.0.0.1')
    probe.close(0)  # a port nobody is listening on, for now
    time.sleep(0.1)
    backend = LiveBackend(host='127.0.0.1', client_name=NAME, state_port=port, control_port=port,
                          camera_port=port)
    try:
        for _ in range(5):
            backend.send(np.array([0.5, 0, 0, 0, 0, 0]))
        time.sleep(0.1)
        pull = zmq.Context.instance().socket(zmq.PULL)
        pull.bind(f'tcp://127.0.0.1:{port}')
        time.sleep(0.6)  # long enough for zmq to reconnect and flush any backlog
        assert not pull.poll(200)
        pull.close(0)
    finally:
        backend.close()


def test_go_home_stops_waiting_when_told_to(env, robot):
    # STOP or a lost marty during homing must end the wait at once (review I3, 2026-12-13);
    # with no more hellos main.py drops a client's homing after HOME_ALIVE_S.
    robot.answer_home = False
    calls = []

    def abort():
        calls.append(1)
        return 'stopped' if len(calls) >= 3 else None
    start = time.monotonic()
    assert env.unwrapped.go_home(abort) == 'stopped'
    assert time.monotonic() - start < 1.0


def test_go_home_returns_none_when_homed(env, robot):
    assert env.unwrapped.go_home(lambda: None) is None


def test_go_home_says_why_homing_failed(env, robot):
    robot.answer_home = False
    threading.Timer(0.2, lambda: robot.update(homes_failed=1, home_error='no encoder reading on Elbow')).start()
    start = time.monotonic()
    with pytest.raises(RuntimeError, match='no encoder reading on Elbow'):
        env.unwrapped.go_home()
    assert time.monotonic() - start < 2.0  # not the whole homing timeout


# ---- poses --------------------------------------------------------------------------------------
def pose_env(robot):
    return make_env('live', host='127.0.0.1', client_name=NAME, state_port=robot.state_port,
                    control_port=robot.control_port, camera_port=robot.camera_port)


def answer_pose(robot, status, reason=None):
    """Once the env asks, say the move is under way, then how it ended."""
    def run():
        while not robot.kinds('pose'):
            time.sleep(0.005)
        m = robot.kinds('pose')[0]
        move = {'client': NAME, 'seq': m['seq'], 'name': m['name'], 'reason': None}
        robot.update(pose_moves=[{**move, 'status': 'moving'}])
        time.sleep(0.3)
        robot.update(pose_moves=[{**move, 'status': status, 'reason': reason}])
    threading.Thread(target=run, daemon=True).start()


def test_go_to_pose_waits_and_keeps_saying_hello():
    robot = FakeRobot()
    robot.update(pose_moves=[{'client': NAME, 'seq': 0, 'name': 'old', 'status': 'failed', 'reason': 'old news'}])
    env = pose_env(robot)
    try:
        answer_pose(robot, 'done')
        assert env.go_to_pose('forward', base_offset=-30) is None
        assert robot.kinds('pose')[0]['base_offset'] == -30 and len(robot.kinds('hello')) >= 2
    finally:
        env.close(); robot.close()


def test_go_to_pose_raises_with_the_reason():
    robot = FakeRobot()
    robot.update(pose_moves=[])
    env = pose_env(robot)
    try:
        answer_pose(robot, 'failed', "Elbow stopped turning")
        with pytest.raises(RuntimeError, match="Elbow stopped turning"):
            env.go_to_pose('forward')
    finally:
        env.close(); robot.close()


def test_go_to_pose_on_an_older_marty_says_to_deploy():
    robot = FakeRobot()
    env = pose_env(robot)
    try:
        with pytest.raises(RuntimeError, match="deploy"):
            env.go_to_pose('forward')
    finally:
        env.close(); robot.close()

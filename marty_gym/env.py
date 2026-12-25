"""MartyEnv: the same env for recording demos and for running a policy.

Streaming, not lockstep: the arm runs in real time on marty. step(action) sends the
action, waits out the control period, and returns the newest state and frame. A policy
server and a demo recorder see observations with the same staleness and their actions
land with the same latency, because both cross the same network.

    env = make_env('live', host='marty.local')
    obs, info = env.reset()            # homes the arm (v1: always)
    obs, _, _, _, info = env.step(a)   # a: [base, shoulder, elbow, tilt, spinner, gripper]

Reward is always 0 and episodes never end on their own: the live arm knows nothing about
tasks. The caller (recorder session, policy loop) decides when an episode is over.
"""
import time

import gymnasium as gym
import numpy as np
from gymnasium import spaces

from marty_gym.live import LiveBackend
from marty_gym.sim import SimBackend

LINK_STALE_S = 0.25  # newest state older than this means the link is not ok
HELLO_EVERY_S = 0.1  # while waiting on homing or a pose, so main.py knows this client is alive
POSE_ANSWER_S = 3.0  # main.py lists a pose request in its state well within this


class MartyEnv(gym.Env):

    metadata = {'render_modes': []}

    def __init__(self, backend, control_hz=20, home_timeout_s=60):
        super().__init__()
        self.backend = backend
        self.control_hz = control_hz
        self.home_timeout_s = home_timeout_s
        self.action_space = spaces.Box(-1.0, 1.0, (6,), np.float32)
        self.observation_space = spaces.Dict({
            'camera_scene': spaces.Box(0, 255, (360, 640, 3), np.uint8),
            'joint_pos': spaces.Box(-np.inf, np.inf, (6,), np.float32),
            'joint_vel': spaces.Box(-np.inf, np.inf, (6,), np.float32),
        })
        self._prev = None        # (joint_pos, state_t) of the last observation
        self._link_stops = None

    @property
    def client_name(self):
        return self.backend.client_name

    def reset(self, *, seed=None, options=None):
        super().reset(seed=seed)
        self.go_home()
        return self.observe()

    def go_home(self, abort=lambda: None):
        """Home the arm and wait; None when home. abort() returning a reason stops waiting at
        once and returns it: without our hellos main.py drops the homing within HOME_ALIVE_S.
        RuntimeError saying why if main.py gives up short of home."""
        before = self.backend.homes_completed()
        failed_before, _ = self.backend.homes_failed()
        self.backend.request_home()
        deadline = time.monotonic() + self.home_timeout_s
        while self.backend.homes_completed() <= before:
            failed, why = self.backend.homes_failed()
            if failed > failed_before:
                raise RuntimeError(f"marty stopped homing: {why}")
            reason = abort()
            if reason:
                return reason
            if time.monotonic() > deadline:
                raise TimeoutError(f"marty didn't finish homing within {self.home_timeout_s} s")
            self.backend.hello()
            time.sleep(HELLO_EVERY_S)
        self._prev = None
        return None

    def go_to_pose(self, name, base_offset=0.0, timeout_s=120, abort=lambda: None):
        """Go to a saved pose, its base turned by base_offset degrees, and wait. None once there;
        RuntimeError saying why if main.py refuses or stops short. abort() as in go_home()."""
        if 'pose_moves' not in self.backend.newest_state()[0]:
            raise RuntimeError("marty's main.py doesn't know poses: deploy it")
        seq = self.backend.request_pose(name, base_offset)
        asked = time.monotonic()
        while True:
            reason = abort()
            if reason:
                return reason
            move = next((m for m in self.backend.newest_state()[0]['pose_moves']
                         if m['client'] == self.client_name and m['seq'] == seq), None)
            if move and move['status'] == 'done':
                self._prev = None
                return None
            if move and move['status'] == 'failed':
                raise RuntimeError(move['reason'])
            waited = time.monotonic() - asked
            if move is None and waited > POSE_ANSWER_S:
                raise TimeoutError("marty didn't answer the pose request")
            if waited > timeout_s:
                raise TimeoutError(f"marty didn't reach {name!r} within {timeout_s} s")
            self.backend.hello()
            time.sleep(HELLO_EVERY_S)

    def request_pose(self, name, base_offset=0.0):
        """Ask for a pose without waiting; the seq its outcome is listed under. The caller keeps
        sending hellos, or main.py stops."""
        return self.backend.request_pose(name, base_offset)

    def pose_move(self, seq):
        """Our pose move listed under seq in marty's newest state ({'status', 'reason', ...}), or None."""
        try:
            state = self.backend.newest_state(0.5)[0]
        except TimeoutError:
            return None
        return next((m for m in state.get('pose_moves', ())
                     if m['client'] == self.client_name and m['seq'] == seq), None)

    def act(self, action):
        """Send one action now, without waiting out the control period (teleop between demos)."""
        action = np.asarray(action, dtype=np.float32)
        if action.shape != (6,) or not np.all(np.isfinite(action)):
            raise ValueError(f"action must be 6 finite numbers, got {action!r}")
        self.backend.send(np.clip(action, -1.0, 1.0))

    def step(self, action):
        start = time.monotonic()
        self.act(action)
        wait = start + 1.0 / self.control_hz - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        obs, info = self.observe()
        return obs, 0.0, False, False, info

    def observe(self):
        """The current observation and info, without sending an action."""
        o = self.backend.observe()
        if self._prev is None or o.state_t <= self._prev[1]:
            vel = np.zeros(6, dtype=np.float32)
        else:
            vel = ((o.joint_pos - self._prev[0]) / (o.state_t - self._prev[1])).astype(np.float32)
        self._prev = (o.joint_pos, o.state_t)

        control = o.state.get('control') or {}
        stops = control.get('link_stops', 0)
        link_ok = (control.get('client') == self.client_name
                   and self.backend.state_age_s() <= LINK_STALE_S
                   and (self._link_stops is None or stops == self._link_stops))
        self._link_stops = stops

        applied = o.state.get('action') if o.state.get('action_source') == 'client' else None
        obs = {'camera_scene': o.frame, 'joint_pos': o.joint_pos, 'joint_vel': vel}
        info = {
            'state_t': o.state_t, 'frame_t': o.frame_t, 'client_t': o.recv_t,
            'frame_age_ms': (o.state_t - o.frame_t) * 1000, 'obs_age_ms': o.age_ms,
            'action_source': o.state.get('action_source'),
            'applied_action': None if applied is None else np.array(applied, dtype=np.float32),
            'session': o.state.get('session'), 'control': control, 'link_ok': bool(link_ok),
            'jpeg': o.jpeg, 'state': o.state,
        }
        return obs, info

    def hello(self, status=None):
        self.backend.hello(status)

    def send_session(self, command):
        self.backend.send_session(command)

    def request_home(self):
        self.backend.request_home()

    def close(self):
        self.backend.close()


def make_env(backend='live', control_hz=20, home_timeout_s=60, **kwargs):
    """'live' takes LiveBackend's arguments (host, client_name, ports); 'sim' takes model."""
    if backend == 'live':
        return MartyEnv(LiveBackend(**kwargs), control_hz, home_timeout_s)
    if backend == 'sim':
        return MartyEnv(SimBackend(**kwargs), control_hz, home_timeout_s)
    raise ValueError(f"unknown backend {backend!r}: 'live' or 'sim'")

"""Marty: one connection to the robot.

State arrives from main.py (SUB 5557), frames from the camera service (SUB 5559, one
subscription shared by every consumer), actions go out to main.py (PUSH 5560), and
commands (calibrate, sessions, bluetooth...) go to main.py's REP (5558). Both state
and frames carry marty's time.monotonic(), so their ages compare directly.

MartyEnv runs on it; so does the station; so will a deployment runtime.
"""
import collections
import io
import math
import os
import socket
import threading
import time
from dataclasses import dataclass

import numpy as np
import zmq

from marty_gym import protocol
from marty_gym.camera import decode

OFFSET_WINDOW = 200  # state arrivals used to estimate the client/marty clock offset
RATE_WINDOW = 30     # frame arrivals used for frame_rate()
NOT_RESPONDING = {'ok': False, 'error': 'main.py not responding'}


HEARTBEAT_IVL_MS = 1000     # state, camera and control sockets ping marty this often...
HEARTBEAT_TIMEOUT_MS = 3000 # ...and redial when no reply comes for this long


def subscriber(ctx, addr, rcvhwm=None):
    """A SUB socket on addr taking every message, that redials a dead link.

    A SUB never sends, so a link to a marty that lost power (no FIN) looks open forever:
    the station sat 'lost' 20 hours on one while its PUSH had long reconnected (2026-12-14).
    ZMTP heartbeats make it ping, and drop the link when the pings go unanswered."""
    s = ctx.socket(zmq.SUB)
    s.setsockopt(zmq.SUBSCRIBE, b'')
    s.setsockopt(zmq.LINGER, 0)
    _redial_when_silent(s)
    if rcvhwm is not None:
        s.setsockopt(zmq.RCVHWM, rcvhwm)
    s.connect(addr)
    return s


def control_pusher(ctx, addr):
    """A PUSH socket to main.py's control port at addr, that redials a dead link.

    A PUSH does send, but TCP retries an unanswered send for many minutes before giving up:
    marty's Wi-Fi address changed and the station showed live joints it couldn't command
    (2026-12-25)."""
    s = ctx.socket(zmq.PUSH)
    s.setsockopt(zmq.LINGER, 0)
    s.setsockopt(zmq.SNDHWM, 10)
    # Queue nothing while main.py is unreachable: a backlog of stale actions
    # delivered on reconnect would move the arm on commands nobody is giving now
    s.setsockopt(zmq.IMMEDIATE, 1)
    _redial_when_silent(s)
    s.connect(addr)
    return s


def _redial_when_silent(s):
    s.setsockopt(zmq.HEARTBEAT_IVL, HEARTBEAT_IVL_MS)
    s.setsockopt(zmq.HEARTBEAT_TIMEOUT, HEARTBEAT_TIMEOUT_MS)


_request_contexts = {}   # addr -> zmq context
_request_contexts_lock = threading.Lock()


def _request_context(addr):
    """A zmq context per address. A context has one I/O thread, and looking up a host that
    is off (marty.local) holds it 5 s a try: sharing one made lab look down with marty."""
    with _request_contexts_lock:
        if addr not in _request_contexts:
            _request_contexts[addr] = zmq.Context()
        return _request_contexts[addr]


def zmq_request(addr, msg, timeout_s, timeout_reply):
    """One JSON request to a REP socket at addr; its reply, or a copy of timeout_reply.
    A fresh REQ socket each call: thread-safe, and a missed reply can't wedge it."""
    s = _request_context(addr).socket(zmq.REQ)
    s.setsockopt(zmq.LINGER, 0)
    try:
        s.connect(addr)
        s.send_json(msg)
        if s.poll(int(timeout_s * 1000)):
            return s.recv_json()
        return dict(timeout_reply)
    finally:
        s.close(0)


@dataclass
class Observation:
    joint_pos: np.ndarray   # (6,) float32: five joints in degrees, gripper 0 open .. 1 closed; NaN unknown
    frame: np.ndarray       # (360, 640, 3) uint8 RGB, the camera's JPEG decoded
    jpeg: bytes             # that JPEG as the camera sent it
    state_t: float          # marty clock
    frame_t: float          # marty clock
    recv_t: float           # client clock, when the state arrived
    age_ms: float           # how much later than best case the state arrived
    state: dict             # main.py's whole state message


def joint_pos_from(state):
    """Five joint angles then gripper position 0..1 between its homed stops; NaN unknown."""
    joints = [math.nan if p is None else float(p) for p in state['joint_pos']]
    g = state.get('gripper')
    if g and g.get('homed') and g.get('closed') != g.get('open'):
        grip = min(max((g['position'] - g['open']) / (g['closed'] - g['open']), 0.0), 1.0)
    else:
        grip = math.nan
    return np.array(joints + [grip], dtype=np.float32)


def decode_jpeg(data):
    from PIL import Image
    with Image.open(io.BytesIO(data)) as img:
        return np.asarray(img.convert('RGB'))


class Marty:


    def __init__(self, host='marty.local', client_name=None, role='env', state_port=protocol.STATE_PORT,
                 control_port=protocol.CONTROL_PORT, camera_port=protocol.CAMERA_PORT,
                 command_port=protocol.COMMAND_PORT):
        # main.py tells clients apart by name only: the pid keeps two on one machine apart
        self.client_name = client_name or f"{role}@{socket.gethostname()}:{os.getpid()}"
        self._command_addr = f"tcp://{host}:{command_port}"
        ctx = zmq.Context.instance()
        self._sub = subscriber(ctx, f"tcp://{host}:{state_port}")
        self._push = control_pusher(ctx, f"tcp://{host}:{control_port}")
        self._cam = subscriber(ctx, f"tcp://{host}:{camera_port}", rcvhwm=2)
        # From the clock, not 0: a new connection under the same name must never match an answer
        # to the last one's request (a pose's old 'done' read as having arrived, 2026-12-19)
        self._seq = time.time_ns() // 1_000_000
        self._lock = threading.Condition()
        self._state = None
        self._state_seq = 0
        self._recv_t = None
        self._offsets = collections.deque(maxlen=OFFSET_WINDOW)
        self._frame = None         # newest frame from the camera
        self._frames = threading.Condition()
        self._arrivals = collections.deque(maxlen=RATE_WINDOW)
        self._observed = None      # (frame, decoded) last handed out by observe()
        self._stop = threading.Event()
        self._readers = [threading.Thread(target=self._read_states, daemon=True),
                         threading.Thread(target=self._read_frames, daemon=True)]
        for t in self._readers:
            t.start()

    def _read_states(self):
        while not self._stop.is_set():
            if not self._sub.poll(100):
                continue
            state = self._sub.recv_json()
            now = time.monotonic()
            with self._lock:
                self._state, self._recv_t = state, now
                self._state_seq += 1
                if 't' in state:
                    self._offsets.append(now - state['t'])
                self._lock.notify_all()

    def _read_frames(self):
        while not self._stop.is_set():
            if not self._cam.poll(100):
                continue
            frame = decode(self._cam.recv_multipart())
            with self._frames:
                self._frame = frame
                self._arrivals.append(time.monotonic())
                self._frames.notify_all()

    def latest_frame(self):
        """The newest camera frame (JPEG + header), or None before the first."""
        with self._frames:
            return self._frame

    def wait_frame(self, after, timeout_s):
        """The newest frame that isn't `after`, waiting up to timeout_s; None if none came.
        Any number of consumers can wait at once: none takes a frame from another."""
        with self._frames:
            self._frames.wait_for(lambda: self._frame is not None and self._frame is not after, timeout_s)
            return self._frame if self._frame is not after else None

    def frame_age_s(self):
        """Seconds since the newest frame arrived; inf before the first."""
        with self._frames:
            return time.monotonic() - self._arrivals[-1] if self._arrivals else math.inf

    def frame_rate(self):
        with self._frames:
            a = list(self._arrivals)
        return (len(a) - 1) / (a[-1] - a[0]) if len(a) > 1 and a[-1] > a[0] else 0.0

    @property
    def state_seq(self):
        with self._lock:
            return self._state_seq

    def wait_state(self, after_seq, timeout_s):
        """(state, seq) once a state newer than after_seq arrives; (newest or None, seq) on timeout.
        No protocol check: the dashboard shows whatever main.py says."""
        with self._lock:
            self._lock.wait_for(lambda: self._state_seq > after_seq, timeout_s)
            return self._state, self._state_seq

    def command(self, cmd, timeout_s=1.0):
        """One command to main.py's REP; its reply, or NOT_RESPONDING after timeout_s."""
        return zmq_request(self._command_addr, cmd, timeout_s, NOT_RESPONDING)

    def _send(self, msg):
        try:
            self._push.send_json(msg, zmq.NOBLOCK)
        except zmq.Again:
            pass  # main.py isn't taking messages; the robot stops on its own

    def _next_seq(self):
        self._seq += 1
        return self._seq

    def send(self, action):
        self._send(protocol.action_msg(self.client_name, self._next_seq(), action))

    def hello(self, status=None):
        self._send(protocol.hello_msg(self.client_name, self._next_seq(), status))

    def send_session(self, command):
        self._send(protocol.session_msg(self.client_name, self._next_seq(), command))

    def request_home(self):
        self._send(protocol.home_msg(self.client_name, self._next_seq()))

    def request_pose(self, name, base_offset=0.0):
        """Ask main.py to go to a saved pose; the seq its outcome is listed under in state."""
        seq = self._next_seq()
        self._send(protocol.pose_msg(self.client_name, seq, name, base_offset))
        return seq

    def newest_state(self, timeout=1.0):
        with self._lock:
            if not self._lock.wait_for(lambda: self._state is not None, timeout):
                raise TimeoutError("no state from main.py (is marty.service running?)")
            state, recv_t = self._state, self._recv_t
        if state.get('protocol') != protocol.PROTOCOL_VERSION:
            raise RuntimeError(f"main.py speaks protocol {state.get('protocol')!r}, this env "
                               f"{protocol.PROTOCOL_VERSION}: update one of them")
        return state, recv_t

    def homes_completed(self):
        return self.newest_state()[0].get('homes_completed', 0)

    def homes_failed(self):
        """(how many homings gave up short of home, why the newest did)."""
        state = self.newest_state()[0]
        return state.get('homes_failed', 0), state.get('home_error')

    def state_age_s(self):
        with self._lock:
            return math.inf if self._recv_t is None else time.monotonic() - self._recv_t

    def observe(self, timeout=1.0):
        state, recv_t = self.newest_state(timeout)
        frame = self.latest_frame() if self._observed is not None else self.wait_frame(None, timeout)
        if frame is None:
            raise TimeoutError("no frames from the camera service (is marty-camera running?)")
        if self._observed is None or self._observed[0] is not frame:
            self._observed = (frame, decode_jpeg(frame.jpeg))
        frame, decoded = self._observed
        with self._lock:
            best = min(self._offsets) if self._offsets else time.monotonic() - state['t']
        age_ms = (time.monotonic() - state['t'] - best) * 1000
        return Observation(joint_pos=joint_pos_from(state), frame=decoded, jpeg=frame.jpeg,
                           state_t=state['t'], frame_t=frame.t, recv_t=recv_t, age_ms=age_ms,
                           state=state)

    def close(self):
        self._stop.set()
        for t in self._readers:
            t.join()
        self._cam.close(0)
        self._sub.close(0)
        self._push.close(0)

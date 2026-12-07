"""The live backend: marty over the network.

State arrives from main.py (SUB 5557), frames from the camera service (SUB 5559),
and actions go out to main.py (PUSH 5560). Both state and frames carry marty's
time.monotonic(), so their ages compare directly.
"""
import collections
import io
import math
import socket
import threading
import time
from dataclasses import dataclass

import numpy as np
import zmq

from marty_gym import protocol
from marty_gym.camera import CameraClient

OFFSET_WINDOW = 200  # state arrivals used to estimate the client/marty clock offset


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


class LiveBackend:

    def __init__(self, host='marty.local', client_name=None, state_port=protocol.STATE_PORT,
                 control_port=protocol.CONTROL_PORT, camera_port=protocol.CAMERA_PORT):
        self.client_name = client_name or f"env@{socket.gethostname()}"
        ctx = zmq.Context.instance()
        self._sub = ctx.socket(zmq.SUB)
        self._sub.setsockopt(zmq.SUBSCRIBE, b'')
        self._sub.setsockopt(zmq.LINGER, 0)
        self._sub.connect(f"tcp://{host}:{state_port}")
        self._push = ctx.socket(zmq.PUSH)
        self._push.setsockopt(zmq.LINGER, 0)
        self._push.setsockopt(zmq.SNDHWM, 10)
        # Queue nothing while main.py is unreachable: a backlog of stale actions
        # delivered on reconnect would move the arm on commands nobody is giving now
        self._push.setsockopt(zmq.IMMEDIATE, 1)
        self._push.connect(f"tcp://{host}:{control_port}")
        self._camera = CameraClient(f"tcp://{host}:{camera_port}")
        self._seq = 0
        self._lock = threading.Condition()
        self._state = None
        self._recv_t = None
        self._offsets = collections.deque(maxlen=OFFSET_WINDOW)
        self._frame = None
        self._decoded = None
        self._stop = threading.Event()
        self._reader = threading.Thread(target=self._read_states, daemon=True)
        self._reader.start()

    def _read_states(self):
        while not self._stop.is_set():
            if not self._sub.poll(100):
                continue
            state = self._sub.recv_json()
            now = time.monotonic()
            with self._lock:
                self._state, self._recv_t = state, now
                if 't' in state:
                    self._offsets.append(now - state['t'])
                self._lock.notify_all()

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

    def state_age_s(self):
        with self._lock:
            return math.inf if self._recv_t is None else time.monotonic() - self._recv_t

    def observe(self, timeout=1.0):
        state, recv_t = self.newest_state(timeout)
        frame = self._camera.latest(timeout=0 if self._frame is not None else timeout)
        if frame is not None:
            self._frame, self._decoded = frame, decode_jpeg(frame.jpeg)
        if self._frame is None:
            raise TimeoutError("no frames from the camera service (is marty-camera running?)")
        with self._lock:
            best = min(self._offsets) if self._offsets else time.monotonic() - state['t']
        age_ms = (time.monotonic() - state['t'] - best) * 1000
        return Observation(joint_pos=joint_pos_from(state), frame=self._decoded, jpeg=self._frame.jpeg,
                           state_t=state['t'], frame_t=self._frame.t, recv_t=recv_t, age_ms=age_ms,
                           state=state)

    def close(self):
        self._stop.set()
        self._reader.join()
        self._camera.close()
        self._sub.close(0)
        self._push.close(0)

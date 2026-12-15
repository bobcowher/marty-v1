"""The station's relay: marty's protocol served on the station's machine, over the station's
one connection to marty. Programs on lab (the VLA server, play.py, tools) connect here as
if this machine were marty, so marty's WiFi carries one copy of its state and camera however
many of them run (two copies made the page's video stutter, 2026-12-14).

    state    PUB   every state the station receives, re-published verbatim
    camera   PUB   every frame the station receives, as marty sends it
    control  PULL  each message passed to marty as it arrives, bytes unchanged
    command  REP   each request passed through the station's command link

Nothing is decided here. Client names travel inside the messages, so marty sees each lab
program as its own client and arbitrates, claims and homes exactly as it does today.
"""
import json
import threading

import zmq

from marty_gym import protocol
from marty_gym.camera import encode

PORTS = {'state': protocol.STATE_PORT, 'command': protocol.COMMAND_PORT,
         'camera': protocol.CAMERA_PORT, 'control': protocol.CONTROL_PORT}
POLL_MS = 100
WAIT_S = 0.5
COMMAND_TIMEOUT_S = 1.0


class MartyRelay:
    """Serves marty's ports for `marty` (the station's Marty client) connected to `robot`.
    ports: name -> port, marty's by default; 0 binds a random port on 127.0.0.1 (tests).
    The sockets are on a zmq context of the relay's own, never marty's shared one."""

    def __init__(self, marty, robot, ports=None, robot_control_port=protocol.CONTROL_PORT):
        self.marty = marty
        self.context = zmq.Context()
        self._stop = threading.Event()
        self._threads = []
        self.ports = {}
        self._socks = {}
        kinds = {'state': zmq.PUB, 'camera': zmq.PUB, 'control': zmq.PULL, 'command': zmq.REP}
        try:
            for name, port in {**PORTS, **(ports or {})}.items():
                sock = self.context.socket(kinds[name])
                sock.setsockopt(zmq.LINGER, 0)
                self._socks[name] = sock
                if port == 0:
                    port = sock.bind_to_random_port('tcp://127.0.0.1')
                else:
                    sock.bind(f'tcp://*:{port}')
                self.ports[name] = port
            # Control to marty on a PUSH of our own: the station's tick thread owns its PUSH
            self._push = self.context.socket(zmq.PUSH)
            self._push.setsockopt(zmq.LINGER, 0)
            self._push.setsockopt(zmq.SNDHWM, 10)
            # As Marty's: queue nothing while marty is unreachable, so no stale actions on reconnect
            self._push.setsockopt(zmq.IMMEDIATE, 1)
            self._push.connect(f'tcp://{robot}:{robot_control_port}')
        except zmq.ZMQError:
            self._close_sockets()
            raise

    def start(self):
        for target in (self._states, self._frames, self._control, self._commands):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)

    def _states(self):
        seq = self.marty.state_seq
        while not self._stop.is_set():
            state, new = self.marty.wait_state(seq, WAIT_S)
            if new != seq and state is not None:
                seq = new
                self._socks['state'].send_json(state)

    def _frames(self):
        last = None
        while not self._stop.is_set():
            frame = self.marty.wait_frame(last, WAIT_S)
            if frame is not None:
                last = frame
                self._socks['camera'].send_multipart(encode(frame))

    def _control(self):
        pull = self._socks['control']
        while not self._stop.is_set():
            if not pull.poll(POLL_MS):
                continue
            raw = pull.recv()
            try:
                self._push.send(raw, zmq.NOBLOCK)
            except zmq.Again:
                pass  # marty unreachable: dropped, as a client's own PUSH would

    def _commands(self):
        rep = self._socks['command']
        while not self._stop.is_set():
            if not rep.poll(POLL_MS):
                continue
            try:
                request = json.loads(rep.recv())
            except ValueError:
                rep.send_json({'ok': False, 'error': 'not JSON'})  # a REP must always answer
                continue
            rep.send_json(self.marty.command(request, timeout_s=COMMAND_TIMEOUT_S))

    def _close_sockets(self):
        for sock in [*self._socks.values(), *([self._push] if hasattr(self, '_push') else [])]:
            sock.close(0)
        self.context.term()

    def close(self):
        self._stop.set()
        for t in self._threads:
            t.join()
        self._close_sockets()

"""main.py's side of client control: actions, heartbeats and session commands arriving
on PULL 5560 from envs and recorders (see marty_gym/protocol.py).

No command, no motion. A client's newest action is re-applied every loop (so soft limits
are re-checked at 50 Hz) for at most HOLD_S after it arrived; then main.py stops, and the
firmware's own 150 ms timeout backs that up. One client controls at a time.

Homing ends a client's turn, it doesn't pause it: lock_out() ignores whoever was sending
actions until they have sent none for CLAIM_S, so a running policy can't take the arm back.
"""
import json
import time

import numpy as np
import zmq

from marty_gym.protocol import CONTROL_PORT, parse

HOLD_S = 0.25         # a client action is used for this long after it arrives (0.1 stopped
                      # the arm at every VLA re-plan on the 3060: predict ~113 ms, 2026-12-14)
CLAIM_S = 1.0         # the controlling client loses control after this long silent
CLIENT_TTL_S = 2.0    # clients are listed this long after their last message
HOME_ALIVE_S = 1.0    # client-requested homing needs a message at least this often
                      # (0.25 s let a Wi-Fi blip strand the arm mid-homing, 2026-12-07)


def arbitrate(pad_action, homing, calibrating, client_action, posing=False):
    """(source, action) for this loop, highest priority first: the robot's pad, then
    homing / calibration / a pose move (the caller runs those), then the controlling client."""
    if pad_action is not None:
        return 'pad', pad_action
    if homing:
        return 'homing', None
    if calibrating:
        return 'calibration', None
    if posing:
        return 'pose', None
    if client_action is not None:
        return 'client', client_action
    return None, None


class ControlLink:

    def __init__(self, port=CONTROL_PORT, clock=time.monotonic):
        """Port 0 binds a random free port on localhost (for tests); see addr."""
        self.clock = clock
        self.sock = zmq.Context.instance().socket(zmq.PULL)
        self.sock.setsockopt(zmq.LINGER, 0)
        if port == 0:
            port = self.sock.bind_to_random_port('tcp://127.0.0.1')
        else:
            self.sock.bind(f"tcp://*:{port}")
        self.addr = f"tcp://127.0.0.1:{port}"
        self._seen = {}          # client -> {'at', 'status'}
        self._acted = {}         # client -> when its last action arrived, used or not
        self._locked_out = set()
        self.controller = None
        self._action = None      # controller's newest action
        self._action_at = None
        self.link_stops = 0
        self._link_stop = False
        self._errors = set()

    def poll(self):
        """Take every pending message; return the session, home and pose messages in order."""
        commands = []
        while True:
            try:
                raw = self.sock.recv(zmq.NOBLOCK)
            except zmq.Again:
                break
            try:
                msg = parse(json.loads(raw))
            except (ValueError, UnicodeDecodeError) as e:
                if str(e) not in self._errors:  # say each problem once, not 50 times a second
                    self._errors.add(str(e))
                    print(f"CONTROL: ignored a message: {e}")
                continue
            now = self.clock()
            client = msg['client']
            entry = self._seen.setdefault(client, {'status': None})
            entry['at'] = now
            if msg['kind'] == 'hello' and msg.get('status') is not None:
                entry['status'] = msg['status']
            elif msg['kind'] == 'action':
                self._take_action(client, msg['action'], now)
            elif msg['kind'] in ('session', 'home', 'pose'):
                commands.append(msg)
        return commands

    def lock_out(self, keep=None):
        """Ignore every client now sending actions, except `keep` (the one that asked for the
        homing), until it has sent none for CLAIM_S. main.py calls this on every homing loop."""
        now = self.clock()
        for client, at in self._acted.items():
            if client != keep and now - at <= CLAIM_S and client not in self._locked_out:
                self._locked_out.add(client)
                print(f"CONTROL: {client} locked out by homing until it stops sending")
        if self.controller in self._locked_out:
            self.controller = self._action = None

    def locked_out(self):
        now = self.clock()
        self._locked_out = {c for c in self._locked_out if now - self._acted[c] <= CLAIM_S}
        return sorted(self._locked_out)

    def _take_action(self, client, action, now):
        locked = client in self.locked_out()  # before this action counts as its newest
        self._acted[client] = now
        if locked:
            return
        if self.controller is not None and self.controller != client:
            if now - self._action_at <= CLAIM_S:
                return  # someone else is driving (its hellos don't count: an idle client lets go)
        self.controller = client
        self._action = np.array(action, dtype=float)
        self._action_at = now

    def client_action(self):
        """The controller's newest action while it is fresh (HOLD_S), else None."""
        if self._action is None:
            return None
        if self.clock() - self._action_at <= HOLD_S:
            return self._action
        if self._action.any():  # it went quiet mid-motion
            self.link_stops += 1
            self._link_stop = True
        self._action = None
        return None

    def driver(self):
        """Who sent actions within CLAIM_S, or None. Unlike state()'s client, hellos don't count."""
        if self.controller is None or self.clock() - self._action_at > CLAIM_S:
            return None
        return self.controller

    def pop_link_stop(self):
        """True once after a hold expired on a nonzero action."""
        stop, self._link_stop = self._link_stop, False
        return stop

    def _age(self, client):
        return self.clock() - self._seen[client]['at']

    def alive(self, name, within=HOME_ALIVE_S):
        return name in self._seen and self._age(name) <= within

    def clients(self):
        return [{'name': name, 'age_ms': round(self._age(name) * 1000, 1), 'status': e['status']}
                for name, e in self._seen.items() if self._age(name) <= CLIENT_TTL_S]

    def gripper_required(self):
        return not any((c['status'] or {}).get('no_gripper') for c in self.clients())

    def state(self):
        controller = self.controller
        if controller is not None and self._age(controller) > CLAIM_S:
            controller = None
        return {'client': controller,
                'age_ms': None if controller is None else round(self._age(controller) * 1000, 1),
                'link_stops': self.link_stops, 'locked_out': self.locked_out()}

    def close(self):
        self.sock.close(0)

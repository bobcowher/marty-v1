"""The wire protocol between clients (envs, recorders) and main.py.

main.py publishes state as JSON on STATE_PORT (PUB) and takes dashboard commands on
COMMAND_PORT (REP). Clients PUSH messages to CONTROL_PORT (main.py PULLs):

    {"v": 1, "client": name, "seq": int, "t_sent": client monotonic, "kind": ..., ...}

    action   "action": 6 floats in -1..1, [base, shoulder, elbow, tilt, spinner, gripper]
    hello    heartbeat, optional "status" dict that main.py republishes verbatim
    session  "command": one of SESSION_COMMANDS, same as from the dashboard
    home     ask main.py to home the arm
    pose     ask main.py to go to the saved pose "name", its base turned by "base_offset" degrees
             (optional). The outcome is in state's "pose_moves", under this client and seq
"""
import math
import re
import time

PROTOCOL_VERSION = 2  # 2: bt commands on the command port (2026-12-06)
STATE_PORT = 5557
COMMAND_PORT = 5558
CAMERA_PORT = 5559
CONTROL_PORT = 5560
INBOX_PORT = 5570    # on lab: the VLA server's command inbox (vla_server), REQ/REP JSON
N_ACTIONS = 6
SESSION_COMMANDS = ('start', 'done', 'held', 'keep', 'discard', 'fumble')
KINDS = ('action', 'hello', 'session', 'home', 'pose')
MAX_BASE_OFFSET_DEG = 60.0


def _msg(client, seq, kind, **fields):
    return {'v': PROTOCOL_VERSION, 'client': client, 'seq': int(seq), 't_sent': time.monotonic(),
            'kind': kind, **fields}


def action_msg(client, seq, action):
    return _msg(client, seq, 'action', action=[float(a) for a in action])


def hello_msg(client, seq, status=None):
    return _msg(client, seq, 'hello', status=status)


def session_msg(client, seq, command):
    return _msg(client, seq, 'session', command=command)


def home_msg(client, seq):
    return _msg(client, seq, 'home')


def pose_msg(client, seq, name, base_offset=0.0):
    return _msg(client, seq, 'pose', name=name, base_offset=float(base_offset))


def parse(msg):
    """msg unchanged if it is a valid client message; ValueError saying why not."""
    if not isinstance(msg, dict):
        raise ValueError("not a JSON object")
    if msg.get('v') != PROTOCOL_VERSION:
        raise ValueError(f"protocol version {msg.get('v')!r}, expected {PROTOCOL_VERSION}")
    client = msg.get('client')
    if not isinstance(client, str) or not client:
        raise ValueError("missing client name")
    kind = msg.get('kind')
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    if kind == 'action':
        action = msg.get('action')
        if (not isinstance(action, list) or len(action) != N_ACTIONS
                or not all(isinstance(a, (int, float)) and not isinstance(a, bool) for a in action)
                or not all(math.isfinite(a) and -1.0 <= a <= 1.0 for a in action)):
            raise ValueError(f"action must be {N_ACTIONS} finite numbers in -1..1, got {action!r}")
    elif kind == 'session':
        if msg.get('command') not in SESSION_COMMANDS:
            raise ValueError(f"unknown session command {msg.get('command')!r}")
    elif kind == 'pose':
        offset = msg.get('base_offset', 0.0)
        if not isinstance(msg.get('name'), str) or type(msg.get('seq')) is not int:
            raise ValueError("pose needs a name and a seq")
        if (not isinstance(offset, (int, float)) or isinstance(offset, bool)
                or not abs(offset) <= MAX_BASE_OFFSET_DEG):  # False for NaN too
            raise ValueError(f"base_offset is at most {MAX_BASE_OFFSET_DEG:.0f} degrees either way, got {offset!r}")
    elif kind == 'hello':
        if msg.get('status') is not None and not isinstance(msg['status'], dict):
            raise ValueError("hello status must be an object")
    return msg


# bt commands on COMMAND_PORT carry a MAC; it is checked before it reaches bluetoothctl
MAC_RE = re.compile(r'([0-9A-F]{2}:){5}[0-9A-F]{2}')


def checked_mac(mac):
    """The MAC upper-cased, or ValueError if it isn't one (fullmatch: no trailing newline)."""
    mac = str(mac).upper()
    if not MAC_RE.fullmatch(mac):
        raise ValueError(f"not a Bluetooth address: {mac!r}")
    return mac

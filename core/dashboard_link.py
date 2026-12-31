"""main.py's side of the dashboard: publish state, take a few commands.

State goes out as JSON on a PUB socket (5557); commands come in on a REP
socket (5558), polled without blocking once per control loop. The dashboard
(the station, station/app.py) is a separate process, usually on another machine,
so a fault there can't stall the arm.
"""
import math
import time

import zmq

from core import poses as pose_moves
from core.calibration import JOINT_NAMES
from core.robot import slow_zone_deg
from marty_gym.protocol import PROTOCOL_VERSION
from marty_gym.teleop import pad_info  # noqa: F401  (state() uses it; shared with the station)

STATE_PORT = 5557
COMMAND_PORT = 5558


ENCODER_FAULTS = {-1: 'no sensor', -2: 'no magnet', -3: 'read error', -4: 'no mux'}


def encoder_status(raw):
    """'ok', or why the firmware has no angle for this encoder."""
    return 'ok' if raw >= 0 else ENCODER_FAULTS.get(raw, 'no sensor')


def state(arm, calibration, pad_state=None, pad_name=None, action=None, homing=False, *,
          link=None, session=None, action_source=None, homes_completed=0, homes_failed=0, home_error=None,
          mover=None, watch=None):
    """Everything the dashboard and clients see, JSON-serializable (None where unknown).

    action is what main.py sent the arm this loop (sticks, homing or a client), None when
    idle; action_source says which. homes_completed counts finished homings, so a client
    that asked for one can tell it finished even if it never saw homing=True. homes_failed
    counts those that gave up short of home, home_error saying why the newest did.
    """
    pos = arm.joint_pos()
    cal = arm.calibration
    gripper = None
    if arm.gripper is not None:
        limits = arm.gripper.limits
        gripper = {'position': int(arm.position[5]), 'homed': limits is not None,
                   'open': limits[0] if limits else None, 'closed': limits[1] if limits else None}
    return {
        'joint_pos': [None if math.isnan(p) else round(p, 1) for p in pos],
        'zeros': [cal[j]['zero_raw'] if j in cal else None for j in range(len(JOINT_NAMES))],
        # no angle goes through an encoder table any more; recordings from 2026-12-25 say True
        # for the base, so this stays to tell them apart
        'corrected': [False] * len(JOINT_NAMES),
        'motor_steps': [int(p) for p in arm.position[:5]],  # since the Mega last reset
        'base_slip': watch.slip if watch else None,  # core/sensor_watch.py
        'limits': [{'min': cal[j]['min_limit'], 'max': cal[j]['max_limit'], 'home': cal[j]['home'],
                    'slow': round(slow_zone_deg(j), 1)}
                   if j in cal else None for j in range(len(JOINT_NAMES))],
        'encoders_ok': [raw >= 0 for raw in arm.encoders],
        'encoder_status': [encoder_status(raw) for raw in arm.encoders],
        'calibrating': calibration.joint,
        'awaiting_confirm': calibration.awaiting_confirm,
        'message': calibration.message,
        'gripper': gripper,
        'pad': pad_info(pad_state, pad_name),
        'action': None if action is None else [round(float(a), 2) for a in action],
        'homing': bool(homing),
        'protocol': PROTOCOL_VERSION,
        'control': link.state() if link else {'client': None, 'age_ms': None, 'link_stops': 0},
        'clients': link.clients() if link else [],
        'session': session.state() if session else None,
        'action_source': action_source,
        'homes_completed': homes_completed,
        'homes_failed': homes_failed,
        'home_error': home_error,
        **(mover.state() if mover else {}),
        't': time.monotonic(),  # same clock as camera frames, for pairing them
    }


def handle(cmd, calibration, session=None, start_check=lambda: None, bt=None, speaker=None, mover=None,
           watch=None):
    """Run one dashboard command; {'ok': True} or {'ok': False, 'error': ...}.

    bt commands ({'cmd': 'bt', 'action': ..., 'mac': ...}) go to a BtWorker, which never
    blocks: 'devices' answers with its snapshot, the rest start a job.
    volume ({'cmd': 'volume'[, 'level': percent]}) reads or sets the speaker (core.speaker),
    which also never blocks.
    pose_moves.COMMANDS save and delete poses and set the rules for moving to them.
    clear_slip dismisses the base sensor alarm."""
    name = cmd.get('cmd')
    if name in pose_moves.COMMANDS:
        return mover.command(cmd) if mover else {'ok': False, 'error': 'no poses'}
    if name == 'clear_slip':
        if watch is None:
            return {'ok': False, 'error': 'the base sensor is not watched'}
        watch.clear()
        return {'ok': True}
    if name == 'volume':
        if speaker is None:
            return {'ok': False, 'error': 'no speaker'}
        error = speaker.set(cmd['level']) if 'level' in cmd else None
        return {'ok': True, 'level': speaker.level} if error is None else {'ok': False, 'error': error}
    if name == 'bt':
        if bt is None:
            return {'ok': False, 'error': 'no bluetooth'}
        if cmd.get('action') == 'devices':
            return {'ok': True, **bt.snapshot()}
        return bt.request(cmd.get('action'), cmd.get('mac'))
    if name in ('set_task', 'session') and session is None:
        return {'ok': False, 'error': 'no session'}
    if name == 'set_task':
        error = session.set_task(cmd.get('task', ''))
        return {'ok': True} if error is None else {'ok': False, 'error': error}
    if name == 'session':
        error = session.command(cmd.get('command'), start_check)
        return {'ok': True} if error is None else {'ok': False, 'error': error}
    if name == 'calibrate':
        joint = cmd.get('joint')
        if not isinstance(joint, int) or not 0 <= joint < len(JOINT_NAMES):
            return {'ok': False, 'error': f"bad joint: {joint!r}"}
        error = calibration.begin(joint)
    elif name == 'home_gripper':
        error = calibration.home_gripper()
    elif name == 'cancel':
        calibration.cancel()
        error = None
    else:
        return {'ok': False, 'error': f"unknown command: {name!r}"}
    return {'ok': True} if error is None else {'ok': False, 'error': error}


class DashboardLink:

    def __init__(self, state_port=STATE_PORT, command_port=COMMAND_PORT):
        """Port 0 binds a random free port (for tests); see state_addr/command_addr."""
        ctx = zmq.Context.instance()
        self.pub = ctx.socket(zmq.PUB)
        self.pub.setsockopt(zmq.SNDHWM, 10)
        self.rep = ctx.socket(zmq.REP)
        self.state_addr = self._bind(self.pub, state_port)
        self.command_addr = self._bind(self.rep, command_port)

    @staticmethod
    def _bind(socket, port):
        if port == 0:
            port = socket.bind_to_random_port('tcp://127.0.0.1')
            return f"tcp://127.0.0.1:{port}"
        socket.bind(f"tcp://*:{port}")
        return f"tcp://127.0.0.1:{port}"

    def publish(self, d):
        try:
            self.pub.send_json(d, zmq.NOBLOCK)
        except zmq.Again:
            pass  # no room: drop this update, the next one replaces it

    def poll(self, handler):
        """Answer at most one pending command. True if it was a gripper homing."""
        try:
            cmd = self.rep.recv_json(zmq.NOBLOCK)
        except zmq.Again:
            return False
        except ValueError:
            self.rep.send_json({'ok': False, 'error': 'bad request'})
            return False
        if not isinstance(cmd, dict):
            self.rep.send_json({'ok': False, 'error': 'bad request'})
            return False
        try:
            reply = handler(cmd)
        except Exception as e:  # a REP socket must always answer, or it jams
            print(f"DASHBOARD: {cmd} failed: {e!r}")
            reply = {'ok': False, 'error': str(e)}
        self.rep.send_json(reply)
        return cmd.get('cmd') == 'home_gripper'

    def close(self):
        self.pub.close(0)
        self.rep.close(0)

import json
import math
import time

import numpy as np
import pytest
import zmq
from pygame_controllers import BUTTONS, State

from core import robot
from core.calibration import Calibration
from core.sensor_watch import SensorWatch
from core.dashboard_link import DashboardLink, handle, state
from test_calibration import make_arm


class FakeGripper:
    limits = (100, 900)


@pytest.fixture
def arm(tmp_path, monkeypatch):
    monkeypatch.setattr(robot, 'CALIBRATION_FILE', str(tmp_path / 'cal.json'))
    arm = make_arm([-1, 943, 3875, -1, -1], {1: robot._derive(1, 943)})
    arm.get_position = lambda: None
    arm.position = [0, 0, 0, 0, 0, 512]
    return arm


def test_state_reports_angles_zeros_and_limits(arm):
    s = state(arm, Calibration(arm, say=lambda t: None))
    json.dumps(s)  # serializable, no NaN
    assert s['joint_pos'][0] is None and s['joint_pos'][1] == pytest.approx(0)
    assert s['zeros'] == [None, 943, None, None, None]
    assert s['limits'][1] == {'min': -52.3, 'max': 102.7, 'home': -22.9, 'slow': robot.LIMIT_SLOW_DEG[1]}
    assert s['limits'][2] is None
    assert s['encoders_ok'] == [False, True, True, False, False]
    assert s['calibrating'] is None and s['awaiting_confirm'] is False
    assert s['gripper'] is None


def test_state_while_calibrating_with_gripper(arm):
    arm.gripper = FakeGripper()
    cal = Calibration(arm, say=lambda t: None)
    cal.begin(2)
    s = state(arm, cal)
    assert s['calibrating'] == 2
    assert s['message'] == cal.message
    assert s['gripper'] == {'position': 512, 'homed': True, 'open': 100, 'closed': 900}


def test_state_reports_live_pad(arm):
    pad = State(left_x=0.5, left_y=-0.25, buttons={b: b == 'Start' for b in BUTTONS}, dpad=(1, 0),
                connected=True, ready=True)
    s = state(arm, Calibration(arm, say=lambda t: None), pad, 'Logitech Dual Action')
    assert s['pad']['connected'] and s['pad']['ready'] and s['pad']['name'] == 'Logitech Dual Action'
    assert s['pad']['left_x'] == 0.5 and s['pad']['left_y'] == -0.25
    assert s['pad']['buttons']['Start'] is True and s['pad']['dpad'] == [1, 0]


def test_state_reports_unplugged_pad(arm):
    s = state(arm, Calibration(arm, say=lambda t: None), State(connected=False), None)
    assert s['pad'] == {'connected': False, 'name': None}


def test_state_numpy_action_is_json(arm):
    s = state(arm, Calibration(arm, say=lambda t: None), action=np.array([0, 0.333, 0, 0, 0, 1.0]), homing=True)
    json.dumps(s)
    assert s['action'] == [0.0, 0.33, 0.0, 0.0, 0.0, 1.0] and s['homing'] is True


def test_state_idle_action_is_null_and_limits_carry_slow_zone(arm):
    s = state(arm, Calibration(arm, say=lambda t: None))
    assert s['action'] is None and s['homing'] is False and s['pad']['connected'] is False
    assert s['limits'][1]['slow'] == robot.LIMIT_SLOW_DEG[1]


def test_handle_calibrate_and_cancel(arm):
    cal = Calibration(arm, say=lambda t: None)
    assert handle({'cmd': 'calibrate', 'joint': 1}, cal) == {'ok': True}
    assert cal.joint == 1
    assert handle({'cmd': 'calibrate', 'joint': 2}, cal) == {'ok': False, 'error': 'already calibrating'}
    assert handle({'cmd': 'cancel'}, cal) == {'ok': True}
    assert not cal.active


def test_handle_passes_calibration_errors_through(arm):
    cal = Calibration(arm, say=lambda t: None)
    reply = handle({'cmd': 'calibrate', 'joint': 3}, cal)
    assert reply['ok'] is False and 'no encoder reading' in reply['error']
    assert handle({'cmd': 'home_gripper'}, cal) == {'ok': False, 'error': 'no gripper connected'}


def test_handle_rejects_bad_commands(arm):
    cal = Calibration(arm, say=lambda t: None)
    assert handle({'cmd': 'dance'}, cal)['ok'] is False
    assert handle({'cmd': 'calibrate', 'joint': 7}, cal)['ok'] is False
    assert handle({'cmd': 'calibrate'}, cal)['ok'] is False


def test_link_round_trip():
    link = DashboardLink(state_port=0, command_port=0)
    ctx = zmq.Context.instance()
    sub = ctx.socket(zmq.SUB)
    sub.setsockopt_string(zmq.SUBSCRIBE, '')
    sub.connect(link.state_addr)
    req = ctx.socket(zmq.REQ)
    req.connect(link.command_addr)
    try:
        assert link.poll(lambda cmd: {'ok': True}) is False  # nothing pending
        req.send_json({'cmd': 'home_gripper'})
        deadline = time.monotonic() + 2
        ran = False
        while not ran and time.monotonic() < deadline:
            ran = link.poll(lambda cmd: {'ok': True, 'echo': cmd['cmd']})
            time.sleep(0.01)
        assert ran is True
        assert req.recv_json() == {'ok': True, 'echo': 'home_gripper'}

        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            link.publish({'hello': 1})
            if sub.poll(50):
                assert sub.recv_json() == {'hello': 1}
                break
        else:
            pytest.fail("no state received")
    finally:
        sub.close(0)
        req.close(0)
        link.close()


def test_state_has_monotonic_timestamp(arm):
    before = time.monotonic()
    s = state(arm, Calibration(arm, say=lambda t: None))
    assert before <= s['t'] <= time.monotonic()


def test_state_says_why_each_encoder_is_down(arm):
    # Firmware codes: -1 no sensor answering, -2 no magnet, -3 read failed, -4 mux not answering
    arm.encoders = [-1, 2048, -2, -3, -4]
    s = state(arm, Calibration(arm, say=lambda t: None))
    assert s['encoder_status'] == ['no sensor', 'ok', 'no magnet', 'read error', 'no mux']
    assert s['encoders_ok'] == [False, True, False, False, False]


def test_state_carries_session_control_and_clients(arm):
    from core.control_link import ControlLink
    from core.session import Session
    link = ControlLink(port=0)
    try:
        s = state(arm, Calibration(arm, say=lambda t: None), link=link, session=Session(),
                  action_source='client', homes_completed=2)
    finally:
        link.close()
    json.dumps(s)
    assert s['protocol'] == 2
    assert s['control'] == {'client': None, 'age_ms': None, 'link_stops': 0, 'locked_out': []}
    assert s['clients'] == []
    assert s['session']['phase'] == 'idle'
    assert s['action_source'] == 'client' and s['homes_completed'] == 2


def test_state_defaults_without_link_or_session(arm):
    s = state(arm, Calibration(arm, say=lambda t: None))
    assert s['session'] is None and s['clients'] == []
    assert s['control'] == {'client': None, 'age_ms': None, 'link_stops': 0}
    assert s['homes_completed'] == 0 and s['action_source'] is None


def test_handle_set_task_and_session_commands(arm):
    from core.session import Session
    cal, session = Calibration(arm, say=lambda t: None), Session()
    assert handle({'cmd': 'set_task', 'task': 'pick up the cup'}, cal, session) == {'ok': True}
    assert handle({'cmd': 'session', 'command': 'start'}, cal, session, lambda: None) == {'ok': True}
    assert session.phase == 'recording'
    assert handle({'cmd': 'session', 'command': 'keep'}, cal, session) == \
        {'ok': False, 'error': "can't keep while recording"}
    assert handle({'cmd': 'session', 'command': 'explode'}, cal, session)['ok'] is False
    assert handle({'cmd': 'set_task', 'task': 'x'}, cal, None)['ok'] is False


def test_handle_routes_bt_commands(arm):
    class Bt:
        def __init__(self):
            self.requests = []

        def snapshot(self):
            return {'devices': [], 'scanning': False, 'busy': None, 'last': None}

        def request(self, action, mac):
            self.requests.append((action, mac))
            return {'ok': True, 'job': 1}
    bt = Bt()
    cal = Calibration(arm, say=lambda t: None)
    assert handle({'cmd': 'bt', 'action': 'devices'}, cal, bt=bt) == {
        'ok': True, 'devices': [], 'scanning': False, 'busy': None, 'last': None}
    assert handle({'cmd': 'bt', 'action': 'pair', 'mac': 'AA:BB:CC:DD:EE:FF'}, cal, bt=bt) == {'ok': True, 'job': 1}
    assert bt.requests == [('pair', 'AA:BB:CC:DD:EE:FF')]
    assert handle({'cmd': 'bt', 'action': 'devices'}, cal)['ok'] is False   # no worker


def test_handle_reads_and_sets_the_speaker_volume(arm):
    class Sp:
        level = 40

        def set(self, level):
            if level == 999:
                return 'volume must be a whole number 0-100'
            self.level = level
    sp = Sp()
    cal = Calibration(arm, say=lambda t: None)
    assert handle({'cmd': 'volume'}, cal, speaker=sp) == {'ok': True, 'level': 40}
    assert handle({'cmd': 'volume', 'level': 60}, cal, speaker=sp) == {'ok': True, 'level': 60}
    assert handle({'cmd': 'volume', 'level': 999}, cal, speaker=sp) == {
        'ok': False, 'error': 'volume must be a whole number 0-100'}
    assert handle({'cmd': 'volume'}, cal)['ok'] is False   # no speaker


def test_state_says_no_joint_is_corrected_by_a_table(arm):
    assert state(arm, Calibration(arm, say=lambda text: None))['corrected'] == [False] * 5


def test_state_reports_failed_homings(arm):
    calibration = Calibration(arm, say=lambda t: None)
    s = state(arm, calibration, homes_failed=2, home_error='no encoder reading on Elbow')
    assert s['homes_failed'] == 2 and s['home_error'] == 'no encoder reading on Elbow'
    assert state(arm, calibration)['homes_failed'] == 0


def test_state_and_dismissal_of_a_slipped_base_sensor(arm, tmp_path):
    cal = Calibration(arm, say=lambda text: None)
    arm.position = [130, 2, 3, 4, 5, 90]
    s = state(arm, cal)
    assert s['motor_steps'] == [130, 2, 3, 4, 5] and s['base_slip'] is None
    watch = SensorWatch(str(tmp_path / 'slip.json'))
    watch.slip = {'moved': 8.0, 'at': '2026-12-30 23:00:00'}
    assert json.loads(json.dumps(state(arm, cal, watch=watch)))['base_slip'] == watch.slip
    assert handle({'cmd': 'clear_slip'}, cal, watch=watch) == {'ok': True}
    assert watch.slip is None
    assert handle({'cmd': 'clear_slip'}, cal)['ok'] is False

"""Moving to saved poses, against an arm that turns the way its actions say."""
import ast
import json
import os

import numpy as np
import pytest

from core import robot
from core.control_link import arbitrate
from core.dashboard_link import handle
from core.poses import DEFAULT_RULES, PoseMover, PoseStore, busy_reason, interruption
from marty_gym.protocol import parse, pose_msg
from test_calibration import make_arm

HOME = [0.0, -22.9, 0.0, -51.9, 0.0]
FORWARD = [0.0, 20.0, 60.0, 0.0, 0.0]
DT = 0.02
DEG_S = 30.0  # at full action


class SimArm:
    """Rig for one Arm: run() is main.py's pose branch, with the joints following along."""

    def __init__(self, store, at=HOME):
        self.arm = make_arm([0] * 5, {j: robot._derive(j, 2048) for j in range(5)})
        self.arm._limited = set()
        self.now = 100.0
        self.arm.clock = lambda: self.now
        self.deg = list(at)
        self.stuck = None
        self.said = []
        self.moved = []  # joints in the order they moved
        self.actions = []
        self.mover = PoseMover(self.arm, store, say=self.said.append, clock=lambda: self.now)
        self.read()

    def read(self):
        for j, d in enumerate(self.deg):
            self.arm.encoders[j] = round(2048 + robot.ANGLE_SIGN[j] * d * 4096 / 360)

    def go(self, name='forward', client='claude', seq=1, offset=0.0, busy=None):
        self.mover.start(parse(pose_msg(client, seq, name, offset)), busy)
        return self.mover.results[client]

    def tick(self, alive=True):
        action = self.mover.step(alive)
        self.now += DT
        if action is None:
            return
        self.actions.append(action)
        action = self.arm._apply_limits(np.array(action, dtype=float))
        for j in np.nonzero(action[:5])[0]:
            if not self.moved or self.moved[-1] != j:
                self.moved.append(int(j))
            if j != self.stuck:
                self.deg[j] += robot.ACTION_SIGN[j] * action[j] * DEG_S * DT
        self.read()

    def run(self, max_s=120):
        end = self.now + max_s
        while self.mover.active and self.now < end:
            self.tick()
        assert not self.mover.active, f"still moving at {self.deg}"


@pytest.fixture
def store(tmp_path):
    s = PoseStore(str(tmp_path / 'poses.json'))
    s.write(poses={'forward': FORWARD})
    return s


def near(a, b):
    return all(abs(x - y) <= 1.2 for x, y in zip(a, b))


# ---- routes -------------------------------------------------------------------------------------
def test_from_home_it_unfolds_in_order_and_arrives(store):
    sim = SimArm(store)
    result = sim.go()
    sim.run()
    assert result['status'] == 'done' and near(sim.deg, FORWARD)
    assert sim.moved == [3, 2, 1]  # tilt, elbow, shoulder: base and spinner were already there


def test_the_unfold_order_is_the_rules(store):
    store.write(rules={**DEFAULT_RULES, 'unfold_order': [1, 2, 0, 3, 4]})
    sim = SimArm(store)
    sim.go()
    sim.run()
    assert sim.moved == [1, 2, 3]


def test_only_the_base_differing_goes_straight_there(store):
    sim = SimArm(store, at=FORWARD)
    result = sim.go(offset=30.0)
    sim.run()
    assert result['status'] == 'done' and sim.moved == [0]
    assert near(sim.deg, [30.0, *FORWARD[1:]])


def test_anything_else_folds_to_home_first(store):
    sim = SimArm(store, at=[40.0, 50.0, 90.0, 20.0, 0.0])
    sim.go()
    visited = []
    while sim.mover.active:
        sim.tick()
        visited.append(list(sim.deg))
    assert near(sim.deg, FORWARD)
    assert any(near(v, HOME) for v in visited)


def test_already_there_is_done_without_moving_or_speaking(store):
    sim = SimArm(store, at=FORWARD)
    assert sim.go()['status'] == 'done'
    assert not sim.mover.active and not sim.said


def test_the_gripper_is_never_touched(store):
    sim = SimArm(store, at=[40.0, 50.0, 90.0, 20.0, 0.0])
    sim.go()
    sim.run()
    assert sim.actions and all(a[5] == 0 for a in sim.actions)


def test_speed_caps_the_unfolding(store):
    store.write(rules={**DEFAULT_RULES, 'speed': 0.2})
    sim = SimArm(store)
    sim.go()
    sim.run()
    assert max(abs(a[:5]).max() for a in sim.actions) == pytest.approx(0.2)


# ---- announcing ---------------------------------------------------------------------------------
def test_it_says_so_and_waits_a_second_before_moving(store):
    sim = SimArm(store)
    sim.go()
    assert sim.said == ["Moving"]
    for _ in range(45):
        sim.tick()
    assert not sim.actions
    for _ in range(10):
        sim.tick()
    assert sim.actions


def test_a_scan_is_announced_once(store):
    sim = SimArm(store, at=FORWARD)
    for seq, offset in enumerate((-30.0, 0.0, 30.0)):
        sim.go(seq=seq, offset=offset)
        sim.run()
    assert sim.said == ["Moving"]
    sim.now += 10
    sim.go(seq=9)
    assert sim.said == ["Moving", "Moving"]


# ---- stopping short -----------------------------------------------------------------------------
def moving_sim(store):
    sim = SimArm(store)
    result = sim.go()
    while not sim.actions:
        sim.tick()
    return sim, result


def test_a_blocked_joint_stops_the_move(store):
    sim, result = moving_sim(store)
    sim.stuck = 2
    sim.run(max_s=60)
    assert result['status'] == 'failed' and 'Elbow stopped turning' in result['reason']


def test_the_client_going_quiet_stops_it(store):
    sim, result = moving_sim(store)
    sim.tick(alive=False)
    assert not sim.mover.active and 'quiet' in result['reason']


def test_stop_pose_ends_the_move_and_the_motors_stop(store):
    sim, result = moving_sim(store)
    assert cmd(sim, 'stop_pose') == {'ok': True}
    assert sim.mover.step(True) is None   # main.py stops the motors on None
    assert not sim.mover.active and result == {**result, 'status': 'failed', 'reason': "stopped from the station"}


def test_stop_pose_with_nothing_moving_is_fine_and_doesnt_stop_the_next_move(store):
    sim = SimArm(store)
    assert cmd(sim, 'stop_pose') == {'ok': True}
    result = sim.go()
    sim.run(max_s=60)
    assert result['status'] == 'done'


def test_losing_an_encoder_stops_it(store):
    sim, result = moving_sim(store)
    sim.arm.encoders[4] = -1
    assert sim.mover.step(True) is None
    assert result['status'] == 'failed' and 'Wrist rotate' in result['reason']


@pytest.mark.parametrize('now, why', [
    (dict(pad_action=np.zeros(6)), 'pad'), (dict(homing=True), 'homing'),
    (dict(calibrating=True), 'calibration'), (dict(phase='recording'), 'demo'),
    (dict(client_action=np.array([0, .5, 0, 0, 0, 0])), 'driving')])
def test_what_interrupts_a_move(now, why):
    quiet = dict(pad_action=None, homing=False, calibrating=False, phase='idle', client_action=None)
    assert interruption(**quiet) is None
    assert interruption(**{**quiet, 'client_action': np.zeros(6)}) is None
    assert why in interruption(**{**quiet, **now})


# ---- refusing -----------------------------------------------------------------------------------
def test_refusals(store):
    sim = SimArm(store)
    assert 'Saved: forward' in sim.go('nope')['reason']
    assert sim.go(busy="a demo is in progress")['reason'] == "a demo is in progress"
    store.poses['edge'] = [70.0, *FORWARD[1:]]
    assert 'outside its limits' in sim.go('edge', offset=30.0)['reason']
    sim.arm.encoders[2] = -1
    assert 'Elbow' in sim.go()['reason']
    assert not sim.mover.active


def test_a_second_client_waits_but_the_same_one_can_change_its_mind(store):
    store.poses['left'] = [40.0, *FORWARD[1:]]
    sim = SimArm(store)
    first = sim.go()
    assert 'already moving for claude' in sim.go('left', client='station')['reason']
    assert first['status'] == 'moving' and sim.mover.active
    second = sim.go('left', seq=2)
    assert first['status'] == 'failed' and second['status'] == 'moving'


def test_who_makes_the_arm_busy():
    assert busy_reason('claude', False, False, 'idle', None) is None
    assert busy_reason('station', False, False, 'idle', 'station') is None
    assert 'vla' in busy_reason('claude', False, False, 'idle', 'vla')
    assert 'demo' in busy_reason('claude', False, False, 'review', None)
    assert 'homing' in busy_reason('claude', True, False, 'idle', None)
    assert 'calibrated' in busy_reason('claude', False, True, 'idle', None)


def test_arbitration_puts_a_pose_move_below_the_pad_homing_and_calibration():
    act = np.ones(6)
    assert arbitrate(act, False, False, None, posing=True)[0] == 'pad'
    assert arbitrate(None, True, False, None, posing=True)[0] == 'homing'
    assert arbitrate(None, False, True, None, posing=True)[0] == 'calibration'
    assert arbitrate(None, False, False, act, posing=True) == ('pose', None)


@pytest.mark.parametrize('over', [{'name': 3}, {'base_offset': 61}, {'base_offset': float('nan')},
                                  {'base_offset': True}, {'seq': 'x'}])
def test_bad_pose_messages_are_rejected(over):
    with pytest.raises(ValueError):
        parse({**pose_msg('claude', 1, 'forward'), **over})


# ---- saving poses and rules ---------------------------------------------------------------------
def cmd(sim, which, **kw):
    return handle({'cmd': which, **kw}, calibration=None, mover=sim.mover)


def test_save_captures_where_the_arm_is_and_survives_a_restart(store):
    sim = SimArm(store, at=[10.0, 5.0, 45.0, -10.0, 0.0])
    assert cmd(sim, 'save_pose', name=' bench left ')['ok']
    assert near(PoseStore(store.path).poses['bench left'], sim.deg)


def test_save_wont_replace_unless_told_to(store):
    sim = SimArm(store, at=[10.0, 5.0, 45.0, -10.0, 0.0])
    assert 'already exists' in cmd(sim, 'save_pose', name='forward')['error']
    assert store.poses['forward'] == FORWARD
    assert cmd(sim, 'save_pose', name='forward', replace=True)['ok']
    assert store.poses['forward'] != FORWARD


def test_save_refuses_bad_names_and_unreachable_poses(store):
    sim = SimArm(store, at=[0.0, 0.0, 2.0, 0.0, 30.0])  # spinner turned with the elbow at rest
    assert "Wrist rotate can't turn" in cmd(sim, 'save_pose', name='x')['error']
    for name in ('', '../x', 'a' * 41, None):
        assert 'pose name' in cmd(sim, 'save_pose', name=name)['error']
    assert list(store.poses) == ['forward']


def test_delete(store):
    sim = SimArm(store)
    assert cmd(sim, 'delete_pose', name='forward')['ok'] and store.poses == {}
    assert 'no pose' in cmd(sim, 'delete_pose', name='forward')['error']


def test_rules_can_be_tuned_and_reset(store):
    sim = SimArm(store)
    assert cmd(sim, 'set_rules', rules={'speed': 0.3, 'direct_joints': [0, 3]})['ok']
    assert PoseStore(store.path).rules == {**DEFAULT_RULES, 'speed': 0.3, 'direct_joints': [0, 3]}
    assert cmd(sim, 'reset_rules')['ok'] and store.rules == DEFAULT_RULES


@pytest.mark.parametrize('bad, why', [
    ({'unfold_order': [4, 3, 2, 1, 0]}, 'Wrist rotate must come after'),
    ({'unfold_order': [3, 2, 0, 1]}, 'every joint once'),
    ({'direct_joints': [4]}, 'can move directly'),
    ({'speed': 0.9}, 'speed is'), ({'speed': None}, 'speed is'),
    ({'scan_angle': 90}, 'scan angle is'), ({'gravity': 1}, 'rules are')])
def test_rules_that_cant_work_are_refused(store, bad, why):
    sim = SimArm(store)
    assert why in cmd(sim, 'set_rules', rules=bad)['error']
    assert store.rules == DEFAULT_RULES


@pytest.mark.parametrize('text', ['{', '[]', '{"poses": {"a": [1, 2]}, "rules": %s}' % json.dumps(DEFAULT_RULES)])
def test_an_unusable_file_is_set_aside_not_overwritten(tmp_path, text):
    path = tmp_path / 'poses.json'
    path.write_text(text)
    s = PoseStore(str(path))
    assert s.poses == {} and s.rules == DEFAULT_RULES
    assert (tmp_path / 'poses.json.bad').read_text() == text


# ---- main.py ------------------------------------------------------------------------------------
def test_main_stops_a_move_before_deciding_who_drives():
    tree = ast.parse(open(os.path.join(os.path.dirname(__file__), '..', 'main.py')).read())
    loop = next(n for n in tree.body if isinstance(n, ast.While))
    lines = [ast.unparse(n) for n in loop.body]
    interrupted = next(i for i, l in enumerate(lines) if 'interruption(' in l)
    arbitrated = next(i for i, l in enumerate(lines) if ' arbitrate(' in l)
    polled = next(i for i, l in enumerate(lines) if 'link.poll()' in l)
    assert polled < interrupted < arbitrated
    assert 'robot.stop()' in lines[interrupted]

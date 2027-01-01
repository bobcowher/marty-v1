import glob
import io
import json

import numpy as np
import pytest
from PIL import Image
from pygame_controllers import State

from station.recorder import DemoRecorder

TASK = "pick up the cup"
JPEG = io.BytesIO()
Image.new('RGB', (640, 360), (10, 20, 30)).save(JPEG, 'JPEG')
JPEG = JPEG.getvalue()


class FakeEnv:
    """MartyEnv as the recorder uses it, with main.py's session rules."""

    client_name = 'recorder@test'
    control_hz = 20

    def __init__(self):
        self.session = {'task': TASK, 'phase': 'idle', 'episode': 0, 'event_seq': 0,
                        'last_event': None, 'fumble': False}
        self.calls = []
        self.steps = []
        self.acts = []
        self.link_ok = True

    def _apply(self, cmd):
        s = self.session
        rules = {'start': ('idle', 'recording'), 'done': ('recording', 'done_hold'),
                 'held': ('done_hold', 'review'), 'keep': ('review', 'idle')}
        if cmd == 'discard' and s['phase'] != 'idle':
            s['phase'] = 'idle'
        elif cmd == 'fumble' and s['phase'] == 'recording':
            s['fumble'] = not s['fumble']
        elif cmd in rules and s['phase'] == rules[cmd][0]:
            s['phase'] = rules[cmd][1]
            if cmd == 'start':
                s['episode'] += 1
                s['fumble'] = False
        else:
            return
        s['last_event'] = cmd
        s['event_seq'] += 1

    def _obs(self):
        obs = {'camera_scene': np.zeros((360, 640, 3), np.uint8),
               'joint_pos': np.arange(6, dtype=np.float32), 'joint_vel': np.zeros(6, np.float32)}
        info = {'jpeg': JPEG, 'applied_action': None, 'link_ok': self.link_ok, 'state_t': 1.0, 'frame_t': 1.0,
                'client_t': 1.0, 'frame_age_ms': 0.0, 'obs_age_ms': 0.0, 'session': dict(self.session),
                'state': {'zeros': [1, 2, 3, 4, 5], 'limits': [None] * 5}}
        return obs, info

    def observe(self):
        return self._obs()

    def reset(self):
        self.calls.append('reset')
        return self._obs()

    def act(self, action):
        self.acts.append(np.array(action))

    def step(self, action):
        self.steps.append(np.array(action))
        obs, info = self._obs()
        return obs, 0.0, False, False, info

    def hello(self, status=None):
        self.calls.append(('hello', status))

    def send_session(self, command):
        self.calls.append(('session', command))
        self._apply(command)

    def request_home(self):
        self.calls.append('home')

    def sessions(self):
        return [c[1] for c in self.calls if isinstance(c, tuple) and c[0] == 'session']


class FakePad:
    def __init__(self):
        self.state = State(ready=True)
        self.presses = set()
        self.buzzes = []
        self.quit_requested = False

    def read(self):
        return self.state

    def pressed(self, name):
        if name in self.presses:
            self.presses.discard(name)
            return True
        return False

    def clear_presses(self):
        self.presses.clear()

    def buzz(self, pulses=1, length=1):
        self.buzzes.append(pulses)

    def move(self, x=0.5):
        self.state = State(left_x=x, ready=True)

    def let_go(self):
        self.state = State(ready=True)


@pytest.fixture
def rig(tmp_path):
    env, pad = FakeEnv(), FakePad()
    rec = DemoRecorder(env, pad, root=str(tmp_path), done_steps=20, max_steps=50, data_commit='test')
    return env, pad, rec, tmp_path


def press(pad, rec, name, ticks=1):
    pad.presses.add(name)
    for _ in range(ticks):
        rec.tick()


def start_demo(env, pad, rec):
    press(pad, rec, 'Start')   # idle: asks main.py to start
    rec.tick()                 # sees recording: opens a shard
    assert rec.mode == 'recording'


def test_start_press_when_idle_requests_session_start(rig):
    env, pad, rec, _ = rig
    press(pad, rec, 'Start')
    assert env.sessions() == ['start']
    assert any(c[0] == 'hello' for c in env.calls if isinstance(c, tuple))


def test_recording_steps_every_tick_and_flags_idle(rig):
    env, pad, rec, _ = rig
    start_demo(env, pad, rec)
    for i in range(5):
        pad.move() if i not in (1, 3) else pad.let_go()
        rec.tick()
    assert len(env.steps) == 5
    assert rec.shard.arrays['idle'][:5].tolist() == [False, True, False, True, False]
    assert rec.status()['step'] == 5


def test_done_hold_records_20_done_steps_then_held_without_homing(rig):
    env, pad, rec, _ = rig
    start_demo(env, pad, rec)
    pad.move()
    rec.tick()
    press(pad, rec, 'Start')          # done
    assert env.session['phase'] == 'done_hold'
    for _ in range(25):
        rec.tick()
    done = rec.shard.arrays['done'][:rec.shard.mem_ctr]
    assert done.sum() == 20
    assert env.sessions()[-1] == 'held'
    assert 'home' not in env.calls    # the arm stays where the demo ended (Robert 2026-12-07)
    assert env.session['phase'] == 'review'


def finish(env, pad, rec):
    start_demo(env, pad, rec)
    pad.move()
    rec.tick()
    press(pad, rec, 'Start')
    for _ in range(21):
        rec.tick()
    assert env.session['phase'] == 'review'


def test_keep_saves_and_discard_drops(rig):
    env, pad, rec, tmp = rig
    finish(env, pad, rec)
    press(pad, rec, 'B')
    rec.tick()
    assert len(glob.glob(f"{tmp}/**/*.npz", recursive=True)) == 1
    assert rec.status()['kept'] == 1 and pad.buzzes[-1] == 1
    finish(env, pad, rec)
    press(pad, rec, 'X')
    rec.tick()
    assert len(glob.glob(f"{tmp}/**/*.npz", recursive=True)) == 1
    assert pad.buzzes[-1] == 2


@pytest.mark.parametrize('button', ['B', 'X'])
def test_a_press_made_before_review_does_not_keep_or_discard(rig, button):
    # The pad latches presses until asked; a keep/discard press during the demo or the
    # done hold used to fire the moment review began (Robert 2026-12-13: no chance to review)
    env, pad, rec, tmp = rig
    start_demo(env, pad, rec)
    pad.move()
    pad.presses.add(button)             # pressed mid-demo, never asked about
    rec.tick()
    press(pad, rec, 'Start')            # done
    pad.presses.add(button)             # and again during the done hold
    for _ in range(21):
        rec.tick()
    assert env.session['phase'] == 'review'
    for _ in range(5):
        rec.tick()
    assert env.session['phase'] == 'review'
    assert env.sessions()[-1] == 'held'
    press(pad, rec, 'B')                # a press during review still keeps
    rec.tick()
    assert len(glob.glob(f"{tmp}/**/*.npz", recursive=True)) == 1


def test_dashboard_keep_works_too(rig):
    env, pad, rec, tmp = rig
    finish(env, pad, rec)
    env.send_session('keep')   # as if pressed on the dashboard
    rec.tick()
    assert len(glob.glob(f"{tmp}/**/*.npz", recursive=True)) == 1


def test_back_discards_and_homes(rig):
    env, pad, rec, tmp = rig
    start_demo(env, pad, rec)
    rec.tick()
    press(pad, rec, 'Back')
    assert env.sessions()[-1] == 'discard' and env.calls[-1] == 'home'
    assert rec.shard is None and env.session['phase'] == 'idle'
    rec.tick()
    assert glob.glob(f"{tmp}/**/*.npz", recursive=True) == []


def test_fumble_and_link_drops_set_exclude_action(rig):
    env, pad, rec, _ = rig
    start_demo(env, pad, rec)
    rec.tick()                                  # 0: normal
    pad.state = State(dpad=(0, 1), ready=True)
    rec.tick()                                  # 1: d-pad edge -> fumble on (from next step)
    rec.tick()                                  # 2: still held, no second toggle; fumbling
    pad.let_go()
    env.link_ok = False
    rec.tick()                                  # 3: link drop
    ex = rec.shard.arrays['exclude_action'][:4].tolist()
    assert env.sessions().count('fumble') == 1
    assert ex == [False, False, True, True]
    assert rec.status()['link_drops'] == 0     # a drop inside a fumble doesn't count
    pad.state = State(dpad=(0, 1), ready=True)
    env.link_ok = True
    rec.tick()                                  # 4: fumble off (from next step)
    pad.let_go()
    env.link_ok = False
    rec.tick()                                  # 5: link drop outside a fumble
    assert rec.shard.arrays['exclude_action'][5]
    assert rec.status()['link_drops'] == 1


def test_no_gripper_zeroes_gripper_action_and_says_so_in_status():
    env, pad = FakeEnv(), FakePad()
    rec = DemoRecorder(env, pad, root='unused', no_gripper=True, data_commit='test')
    start_demo(env, pad, rec)
    pad.state = State(buttons={**State().buttons, 'RT': True}, ready=True)
    rec.tick()
    assert env.steps[-1][5] == 0
    assert rec.status()['no_gripper'] is True


def test_max_steps_discards(rig):
    env, pad, rec, _ = rig
    start_demo(env, pad, rec)
    pad.move()
    for _ in range(51):
        rec.tick()
    assert 'discard' in env.sessions() and env.session['phase'] == 'idle'
    assert pad.buzzes[-1] == 2


def test_discard_from_dashboard_mid_demo_drops_the_shard(rig):
    env, pad, rec, _ = rig
    start_demo(env, pad, rec)
    rec.tick()
    env.send_session('discard')
    rec.tick()
    assert rec.shard is None


def test_starting_a_demo_does_not_home(rig):
    env, pad, rec, _ = rig
    start_demo(env, pad, rec)
    assert 'reset' not in env.calls and 'home' not in env.calls   # Robert 2026-12-07: Back homes
    assert rec.shard is not None


@pytest.mark.parametrize('when', ['done_hold', 'review'])
def test_start_pressed_before_a_demo_closes_does_not_start_the_next(rig, when):
    env, pad, rec, _ = rig
    start_demo(env, pad, rec)
    rec.tick()
    press(pad, rec, 'Start')               # done
    if when == 'done_hold':
        pad.presses.add('Start')           # an extra press while the done steps run
    for _ in range(21):
        rec.tick()
    if when == 'review':
        pad.presses.add('Start')           # an extra press while it waits for review
    press(pad, rec, 'B')
    rec.tick()                             # kept: idle again
    for _ in range(3):
        rec.tick()
    assert env.sessions().count('start') == 1 and env.session['phase'] == 'idle'
    press(pad, rec, 'Start')               # a fresh press does start the next one
    assert env.sessions().count('start') == 2


def test_start_pressed_during_a_discard_does_not_start_the_next(rig):
    env, pad, rec, _ = rig
    start_demo(env, pad, rec)
    rec.tick()
    pad.presses.update({'Back', 'Start'})  # Back discards; the Start is stale by then
    rec.tick()
    rec.tick()
    assert env.sessions().count('start') == 1


def test_idle_drives_the_arm_from_the_pad(rig):
    env, pad, rec, _ = rig
    pad.move(0.5)
    rec.tick()
    assert len(env.acts) == 1 and env.acts[0][0] != 0
    assert env.steps == []                       # driven, not recorded


def test_idle_unready_pad_sends_nothing(rig):
    env, pad, rec, _ = rig
    pad.state = State(left_x=0.9, ready=False)   # sticks not centered yet: no stale input
    rec.tick()
    assert env.acts == []


def test_idle_pad_at_rest_sends_nothing(rig):
    # An idle station must not hold the arm: main.py gives control to whichever client
    # sent an action in the last second, so zeros every loop locked other clients out
    # (a policy on lab, play.py). Design v2, 2026-12-13.
    env, pad, rec, _ = rig
    for _ in range(5):
        rec.tick()
    assert env.acts == []


def test_letting_go_sends_one_stop_then_nothing(rig):
    env, pad, rec, _ = rig
    pad.move(0.5)
    rec.tick()
    rec.tick()
    pad.let_go()
    for _ in range(5):
        rec.tick()
    assert len(env.acts) == 3
    assert np.array_equal(env.acts[-1], np.zeros(6))   # stops now, not after main.py's hold
    pad.move(-0.5)                                     # touching the pad drives again
    rec.tick()
    assert len(env.acts) == 4 and env.acts[-1][0] != 0


def test_unplugging_mid_move_sends_a_stop(rig):
    env, pad, rec, _ = rig
    pad.move(0.5)
    rec.tick()
    pad.state = State(ready=False)
    rec.tick()
    rec.tick()
    assert len(env.acts) == 2 and np.array_equal(env.acts[-1], np.zeros(6))


def test_after_a_demo_the_idle_pad_sends_nothing(rig):
    env, pad, rec, _ = rig
    finish(env, pad, rec)
    press(pad, rec, 'B')
    rec.tick()
    sent = len(env.acts)
    pad.let_go()
    for _ in range(5):
        rec.tick()
    assert len(env.acts) == sent


def test_idle_no_gripper_zeroes_the_gripper():
    env, pad = FakeEnv(), FakePad()
    rec = DemoRecorder(env, pad, root='/tmp/unused', no_gripper=True)
    pad.state = State(left_x=0.5, ready=True, buttons={**State().buttons, 'RT': True})
    rec.tick()
    assert env.acts[-1][0] != 0 and env.acts[-1][5] == 0.0
    pad.state = State(ready=True, buttons={**State().buttons, 'RT': True})
    rec.tick()
    rec.tick()
    assert len(env.acts) == 2   # gripper alone is no motion here: one stop, then nothing


def test_review_sends_no_actions(rig):
    env, pad, rec, _ = rig
    finish(env, pad, rec)
    sent = len(env.acts)
    pad.move(0.5)
    rec.tick()
    rec.tick()
    assert len(env.acts) == sent


# ---- RUN tab (2026-12-13): the pad can't start demos while a policy may be running ----------

def test_run_mode_ignores_start(rig):
    env, pad, rec, _ = rig
    rec.set_mode('run')
    press(pad, rec, 'Start')
    assert env.sessions() == []
    rec.set_mode('record')
    press(pad, rec, 'Start')
    assert env.sessions() == ['start']


def test_run_mode_still_drives_and_homes(rig):
    env, pad, rec, _ = rig
    rec.set_mode('run')
    pad.move()
    rec.tick()
    assert env.acts and env.acts[-1].any()
    press(pad, rec, 'Back')
    assert env.calls.count('home') == 1


def test_switching_to_run_mid_demo_is_refused(rig):
    env, pad, rec, _ = rig
    start_demo(env, pad, rec)
    with pytest.raises(RuntimeError):
        rec.set_mode('run')
    assert rec.run_mode is False


def test_unknown_mode_is_refused(rig):
    _, _, rec, _ = rig
    with pytest.raises(ValueError):
        rec.set_mode('drive')


def test_the_page_can_home_the_arm(rig):
    env, pad, rec, _ = rig
    rec.set_mode('run')
    rec.request_home()
    assert env.calls.count('home') == 0   # the control loop sends it, not the page's thread
    rec.tick()
    assert env.calls.count('home') == 1
    rec.tick()
    assert env.calls.count('home') == 1   # once per press


def test_the_page_cannot_home_mid_demo(rig):
    env, pad, rec, _ = rig
    start_demo(env, pad, rec)
    with pytest.raises(RuntimeError):
        rec.request_home()


@pytest.mark.parametrize('demos_before', [1, 5])
def test_records_after_marty_restarts(rig, demos_before):
    """marty's episode count starts again at 0 with main.py; the station's last one doesn't
    (2026-12-16: it stayed at 38, and no demo was recorded until marty passed it)."""
    env, pad, rec, _ = rig
    for _ in range(demos_before):
        start_demo(env, pad, rec)
        env._apply('discard')
        rec.tick()
    env.session.update(phase='idle', episode=0, event_seq=0, last_event=None)  # marty rebooted
    rec.tick()
    start_demo(env, pad, rec)
    press(pad, rec, 'Start')
    assert rec.mode == 'done_hold'


def test_a_dropped_demo_still_shown_as_recording_does_not_begin_again(rig):
    """After a drop, states from before the discard still say recording: same episode, same demo."""
    env, pad, rec, _ = rig
    start_demo(env, pad, rec)
    press(pad, rec, 'Back')
    assert rec.mode == 'idle'
    env.session['phase'] = 'recording'
    rec.tick()
    assert rec.mode == 'idle'


def marty_reboots(env):
    env.session.update(phase='idle', episode=0, event_seq=0, last_event=None)


@pytest.mark.parametrize('button, saved', [('B', 1), ('X', 0)])
def test_a_demo_in_review_survives_a_marty_restart(rig, button, saved):
    """main.py comes back idle with no memory of the demo; that read as a discard."""
    env, pad, rec, tmp = rig
    finish(env, pad, rec)
    marty_reboots(env)
    for _ in range(5):
        rec.tick()
    assert rec.mode == 'review' and rec.shard is not None
    press(pad, rec, button)
    assert rec.mode == 'idle'
    assert len(glob.glob(f"{tmp}/**/*.npz", recursive=True)) == saved
    start_demo(env, pad, rec)   # and the next demo records


def test_no_new_demo_starts_over_one_still_waiting_after_a_restart(rig):
    env, pad, rec, tmp = rig
    finish(env, pad, rec)
    marty_reboots(env)
    rec.tick()
    env._apply('start')         # the page's START; its episode is 1, the waiting demo's too
    rec.tick()
    assert env.session['phase'] == 'idle' and env.sessions()[-1] == 'discard'
    rec.tick()
    assert rec.mode == 'review'
    press(pad, rec, 'B')
    assert len(glob.glob(f"{tmp}/**/*.npz", recursive=True)) == 1


def test_page_go_is_sent_once_on_the_next_tick_and_refused_mid_demo(rig):
    env, pad, rec, _ = rig
    env.request_pose = lambda name, offset: env.calls.append(('pose', name, offset)) or 7
    rec.request_pose('forward')
    rec.tick()
    rec.tick()
    assert [c for c in env.calls if c[0] == 'pose'] == [('pose', 'forward', 0.0)]
    start_demo(env, pad, rec)
    with pytest.raises(RuntimeError):
        rec.request_pose('forward')


def test_a_go_can_be_followed_until_marty_says_how_it_ended(rig):
    env, pad, rec, _ = rig
    moves = {}
    env.request_pose = lambda name, offset: 7
    env.pose_move = moves.get
    first = rec.request_pose('forward', -30.0)
    assert rec.pose_progress(first) == {'status': 'waiting', 'reason': None}   # not sent yet
    rec.tick()
    assert rec.pose_progress(first)['status'] == 'waiting'                    # marty hasn't listed it
    moves[7] = {'status': 'moving', 'reason': None}
    assert rec.pose_progress(first)['status'] == 'moving'
    moves[7] = {'status': 'failed', 'reason': 'stopped from the station'}
    assert rec.pose_progress(first) == {'status': 'failed', 'reason': 'stopped from the station'}
    second = rec.request_pose('forward')
    rec.request_home()
    rec.tick()                                                                # HOME wins: never sent
    assert rec.pose_progress(second)['status'] == 'failed'
    assert rec.pose_progress(first)['reason'] == 'stopped from the station'   # still its own answer
    rec.request_pose('forward')
    rec.tick()
    assert 'replaced' in rec.pose_progress(first)['reason']
    assert rec.pose_progress(99)['reason'] == 'no such move'


@pytest.mark.parametrize('when', ['before', 'during', 'never'])
def test_a_demo_with_a_slipped_base_sensor_is_marked(rig, when, monkeypatch):
    env, pad, rec, root = rig
    slip = {'moved': 8.0, 'at': '2026-12-30 23:00:00'}
    now = {'slip': slip if when == 'before' else None}
    plain = env._obs

    def obs():
        o, info = plain()
        info['state']['base_slip'] = now['slip']
        return o, info
    monkeypatch.setattr(env, '_obs', obs)
    start_demo(env, pad, rec)
    rec.tick()
    now['slip'] = slip if when == 'during' else None
    rec.tick()
    now['slip'] = None  # dismissed before the demo ends: still a bad demo
    press(pad, rec, 'Start')
    for _ in range(21):
        rec.tick()
    assert rec.status()['base_slip'] is (when != 'never')
    press(pad, rec, 'B', ticks=2)
    with np.load(glob.glob(str(root / '*' / '*.npz'))[0]) as z:
        saved = json.loads(str(z['calibration']))
    assert saved['base_slip'] == (None if when == 'never' else slip)
    assert saved['zeros'] == [1, 2, 3, 4, 5]


# The bottom face button (pad name 'A'; B on an 8BitDo) swaps to the linked task
OTHER = "put the cup down"


@pytest.fixture
def swap_rig(rig):
    env, pad, rec, _ = rig
    asked = []

    def swap(task):
        asked.append(task)
        env.session['task'] = OTHER if task == TASK else TASK
        return env.session['task']
    rec.swap_task = swap
    return env, pad, rec, asked


def test_bottom_button_swaps_to_the_linked_task_and_back(swap_rig):
    env, pad, rec, asked = swap_rig
    press(pad, rec, 'A')
    press(pad, rec, 'A')
    assert asked == [TASK, OTHER] and pad.buzzes == [1, 1]
    assert 'home' not in env.calls and env.sessions() == []


def test_start_right_after_a_swap_records_the_linked_task(swap_rig):
    env, pad, rec, _ = swap_rig
    pad.presses.add('A')
    press(pad, rec, 'Start', ticks=3)     # both pressed within one tick
    assert rec.mode == 'recording' and rec.shard.task_description == OTHER


def test_no_link_buzzes_twice_and_changes_nothing(rig):
    env, pad, rec, _ = rig

    def refuse(task):
        raise RuntimeError("no task is linked to this one")
    rec.swap_task = refuse
    press(pad, rec, 'A')
    assert pad.buzzes == [2] and env.session['task'] == TASK and 'home' not in env.calls


def test_a_swap_press_during_a_demo_or_its_review_does_nothing_then_or_later(swap_rig):
    env, pad, rec, asked = swap_rig
    start_demo(env, pad, rec)
    press(pad, rec, 'A', ticks=3)
    press(pad, rec, 'Start', ticks=25)
    assert rec.mode == 'review'
    press(pad, rec, 'A', ticks=3)
    press(pad, rec, 'B', ticks=4)         # keep
    assert rec.mode == 'idle' and asked == []


def test_a_swap_press_on_the_run_tab_does_nothing_then_or_later(swap_rig):
    env, pad, rec, asked = swap_rig
    rec.set_mode('run')
    press(pad, rec, 'A', ticks=2)
    rec.set_mode('record')
    rec.tick()
    assert asked == [] and pad.buzzes == []


def test_back_still_homes_with_a_linked_task(swap_rig):
    env, pad, rec, asked = swap_rig
    press(pad, rec, 'Back')
    assert 'home' in env.calls and asked == []

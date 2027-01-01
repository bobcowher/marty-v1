"""Record demos through MartyEnv, the env a policy will run in.

main.py owns the session (task, phase); the dashboard's RECORD tab and this
recorder's pad both send it commands. The recorder follows the phase it sees in
each observation's info['session'] and records while it is `recording` / `done_hold`.

Client pad:
    Start   start a demo (idle) / done (recording)
    Right / left face button   keep / discard (review; Xbox B / X, 8BitDo A / Y)
    Bottom face button   swap to the linked task (idle; Xbox A, 8BitDo B; station/links.py)
    Back    go home; during a demo, discard it
    D-pad   start or end a fumble (its steps stay out of the action loss)

In run mode (the page's RUN tab) Start and the swap are ignored, so no demo starts while a policy may be
driving; the pad still drives and Back still homes.

Between demos (idle) the pad drives the arm without recording, with main.py's robot pad
still overriding it. A pad at rest sends nothing (one stop when it lets go), so an idle
station leaves the arm free for another client such as a policy. Nothing is sent while a
finished demo waits for review; the arm stays where the demo ended.

Every control step is recorded, idle ones included (flagged by the shard); the
reader filters. After done, done_steps more steps are recorded labelled done while
the operator keeps driving or lets go, then the demo waits for keep / discard.
Nothing homes on its own: Back homes the arm when the operator wants it.
"""
import json
import subprocess

import numpy as np

from marty_gym.teleop import action_from
from marty_v1_data import DatasetShard

HELLO_EVERY = 10  # ticks between status hellos while stepping (the actions keep us alive anyway)


def git_commit(path='.'):
    try:
        return subprocess.run(['git', '-C', path, 'rev-parse', 'HEAD'], capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ''


class DemoRecorder:

    def __init__(self, env, pad, root='dataset', done_steps=40, max_steps=2400, no_gripper=False,
                 data_commit=None, swap_task=None):
        """swap_task(task): make the task linked to this one marty's task and return it;
        raises RuntimeError or ValueError saying why not."""
        self.env = env
        self.swap_task = swap_task
        self.pad = pad
        self.root = root
        self.done_steps = done_steps
        self.max_steps = max_steps
        self.no_gripper = no_gripper
        self.data_commit = git_commit() if data_commit is None else data_commit
        self.mode = 'idle'        # idle | recording | done_hold | review
        self.shard = None
        self.obs = self.info = None
        self.last_episode = 0
        self.kept = 0
        self.link_drops = 0
        self.base_slip = None     # this demo's base sensor slip (core/sensor_watch.py on marty)
        self.done_left = 0
        self.forgotten = False    # main.py restarted during review: only our pad keeps or discards
        self.ticks = 0
        self._dpad_held = False
        self._driving = False     # the idle pad's last action moved the arm
        self.run_mode = False     # the page is on its RUN tab: the pad can't start demos
        self._home_wanted = False  # the page's HOME, sent on the next tick
        self._pose_wanted = None   # the page's GO, likewise; our hellos keep the move alive
        self._pose_asks = 0        # GOs asked for, so a caller can follow its own move
        self._pose_sent = (0, None)  # (ask id, the seq marty lists it under): the newest sent

    def set_mode(self, mode):
        """'record' or 'run' (the page's tab). Run is refused while a demo is in progress."""
        if mode not in ('record', 'run'):
            raise ValueError(f"mode is 'record' or 'run', not {mode!r}")
        if mode == 'run' and self.mode != 'idle':
            raise RuntimeError("a demo is in progress: keep or discard it first")
        self.run_mode = mode == 'run'

    def request_home(self):
        """The page's HOME (what Back does). Refused while a demo is in progress."""
        if self.mode != 'idle':
            raise RuntimeError("a demo is in progress: keep or discard it first")
        self._home_wanted = True

    def request_pose(self, name, base_offset=0.0):
        """The page's GO (or an agent's): an id for pose_progress(). Refused mid-demo."""
        if self.mode != 'idle':
            raise RuntimeError("a demo is in progress: keep or discard it first")
        self._pose_asks += 1
        self._pose_wanted = (self._pose_asks, name, base_offset)
        return self._pose_asks

    def pose_progress(self, ask):
        """What became of request_pose()'s ask: {'status': 'waiting' | 'moving' | 'done' | 'failed',
        'reason'}. Only the newest ask is followed: an older one was replaced."""
        if self._pose_wanted is not None and self._pose_wanted[0] == ask:
            return {'status': 'waiting', 'reason': None}
        sent, seq = self._pose_sent
        if ask != sent:
            reason = ("replaced by a newer move, or HOME was asked for first" if 0 < ask <= self._pose_asks
                      else "no such move")
            return {'status': 'failed', 'reason': reason}
        move = self.env.pose_move(seq)
        if move is None:
            return {'status': 'waiting', 'reason': None}  # marty hasn't listed it yet
        return {'status': move['status'], 'reason': move['reason']}

    def status(self):
        return {'phase': self.mode, 'episode': self.last_episode,
                'step': self.shard.mem_ctr if self.shard is not None else 0,
                'kept': self.kept, 'link_drops': self.link_drops, 'no_gripper': self.no_gripper,
                'base_slip': self.base_slip is not None}

    def tick(self):
        """One control period."""
        self.ticks += 1
        pad_state = self.pad.read()
        if self.mode in ('recording', 'done_hold'):
            self._record(pad_state)
        else:
            self._wait(pad_state)

    # ---- not stepping: idle or reviewing ----------------------------------------------------
    def _wait(self, pad_state):
        _, info = self.env.observe()
        session = info['session'] or {}
        self.env.hello(self.status())
        phase = session.get('phase')

        if self.mode == 'review':
            if session.get('episode', self.last_episode) < self.last_episode:
                self.forgotten = True  # main.py restarted: its idle isn't a discard
            if self.forgotten:
                if phase != 'idle':
                    self.env.send_session('discard')  # no new demo until this one is answered
                if self.pad.pressed('B'):
                    self._finish(keep=True)
                elif self.pad.pressed('X'):
                    self._finish(keep=False)
            elif phase == 'idle':
                self._finish(keep=session.get('last_event') == 'keep')
            elif self.pad.pressed('B'):
                self.env.send_session('keep')
            elif self.pad.pressed('X'):
                self.env.send_session('discard')
            return

        self._drive(self._pad_action(pad_state))  # between demos the pad just drives
        if session.get('episode', self.last_episode) < self.last_episode:
            self.last_episode = 0  # main.py restarted and counts from 0 again
        if phase == 'recording' and session.get('episode', 0) > self.last_episode:
            self._begin(session)
        elif self.pad.pressed('A') and phase == 'idle' and not self.run_mode and self.swap_task:
            self._swap(session.get('task') or '')
        elif self.pad.pressed('Start') and phase == 'idle' and not self.run_mode:
            self.env.send_session('start')
        elif self.pad.pressed('Back') or self._home_wanted:
            self._home_wanted = False
            self._pose_wanted = None
            self.env.request_home()
        elif self._pose_wanted is not None:
            (ask, name, offset), self._pose_wanted = self._pose_wanted, None
            self._pose_sent = (ask, self.env.request_pose(name, offset))

    def _swap(self, task):
        """Done before the next tick, so a Start pressed right after can't record the old task."""
        try:
            print(f"Task: {self.swap_task(task)}")
            self.pad.buzz(1)
        except (RuntimeError, ValueError) as e:
            print(f"Task not swapped: {e}")
            self.pad.buzz(2)

    def _drive(self, action):
        """Send the pad's action while it moves, one stop when it stops, then nothing.

        main.py gives the arm to whichever client sent an action in the last second, so an
        idle station sending zeros would hold it forever and lock out a policy (design v2).
        """
        if action.any() or self._driving:  # a zero right after moving stops it now
            self.env.act(action)
        self._driving = bool(action.any())

    def _pad_action(self, pad_state):
        """The pad's action; zeros when it isn't ready (sticks not centered yet, or unplugged)."""
        action = action_from(pad_state)
        action = np.zeros(6) if action is None else np.asarray(action, dtype=float)
        if self.no_gripper:
            action[5] = 0.0
        return action

    def _begin(self, session):
        self.last_episode = session['episode']
        print(f"\nDemo {self.last_episode}: {session['task']}.")
        # No homing: the demo starts wherever the arm is; Back homes when wanted (Robert 2026-12-07)
        self.obs, self.info = self.env.observe()
        state = self.info.get('state') or {}
        self.shard = DatasetShard(self.max_steps + self.done_steps + 1, session['task'],
                                  control_hz=self.env.control_hz, gripper_present=not self.no_gripper,
                                  calibration={'zeros': state.get('zeros'), 'limits': state.get('limits'),
                                               'corrected': state.get('corrected')},
                                  marty_commit=state.get('commit', ''), data_commit=self.data_commit,
                                  root=self.root)
        self.link_drops = 0
        self.base_slip = state.get('base_slip')
        self.forgotten = False
        self._driving = False  # the demo's own steps take over sending
        self.mode = 'recording'
        print("Recording. Start again when done, Back to throw it away, d-pad for a fumble.")

    # ---- stepping ---------------------------------------------------------------------------
    def _record(self, pad_state):
        if self.mode == 'recording':
            if self.pad.pressed('Back'):
                self.env.send_session('discard')
                self.env.request_home()
                self._drop("Back: discarded, going home.")
                return
            if self.pad.pressed('Start'):
                self.env.send_session('done')
            dpad = any(pad_state.dpad)
            if dpad and not self._dpad_held:
                self.env.send_session('fumble')
            self._dpad_held = dpad

        action = self._pad_action(pad_state)
        obs, _, _, _, info = self.env.step(action)

        session_then = self.info.get('session') or {}  # the session as it was for self.obs
        done = self.mode == 'done_hold'
        fumbling = bool(session_then.get('fumble')) and not done
        link_ok = bool(info['link_ok'])
        self.shard.store(self.obs, action, {**self.info, 'link_ok': link_ok,
                                            'applied_action': info.get('applied_action')},
                         done=done, exclude_action=fumbling or not link_ok)
        if not link_ok and not fumbling:
            self.link_drops += 1
        self.obs, self.info = obs, info
        self.base_slip = self.base_slip or (info.get('state') or {}).get('base_slip')
        if self.ticks % HELLO_EVERY == 0:
            self.env.hello(self.status())

        phase = (info['session'] or {}).get('phase')
        if self.mode == 'recording':
            if phase == 'done_hold':
                self.mode, self.done_left = 'done_hold', self.done_steps
                print(f"Done. Keep driving or let go: {self.done_steps} more steps are recorded as done.")
            elif phase != 'recording':
                self._drop("Discarded.")
            elif self.shard.mem_ctr >= self.max_steps:
                self.env.send_session('discard')
                self._drop(f"No done in {self.max_steps} steps: discarded.")
        elif self.mode == 'done_hold':
            self.done_left -= 1
            if phase != 'done_hold':
                self._drop("Discarded.")
            elif self.done_left <= 0:
                self.env.send_session('held')  # no homing here: the arm stays where the demo ended
                self.mode = 'review'
                # Only a press made during review keeps or discards: the pad latches presses
                # until asked, and one from the demo or done hold ended review on the spot.
                self.pad.clear_presses()
                print("Right face button to keep, left to discard (8BitDo: A / Y; Xbox: B / X), "
                      "or KEEP / DISCARD on the dashboard.")

    def _drop(self, message):
        print(message)
        self.shard = None
        self.mode = 'idle'
        self.pad.clear_presses()  # a Start pressed before the demo closed must not open the next one
        self.pad.buzz(2)

    def _finish(self, keep):
        if keep:
            calibration = json.loads(self.shard.meta['calibration'])
            self.shard.meta['calibration'] = json.dumps({**calibration, 'base_slip': self.base_slip})
            path = self.shard.save()
            self.kept += 1
            self.pad.buzz(3 if self.link_drops else 1)
            print(f"Kept {path}. {self.kept} kept this session.")
        else:
            self.pad.buzz(2)
            print("Discarded.")
        self.shard = None
        self.mode = 'idle'
        self.pad.clear_presses()  # a Start pressed before the demo closed must not open the next one

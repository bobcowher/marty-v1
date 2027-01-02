"""The VLA server's logic, with no network and no torch: tested with fakes.

A command runs the policy (marty-v1-vla's Agent.rollout) until it fires done or hits its
step limit, then homes. STOP, losing marty or a policy error end it where the arm is.
"""
import json
import os
import threading
import time
import traceback

# A frame or state this old means marty's camera or main.py stopped: end the run. Not
# MartyEnv's link_ok, which is also false whenever marty's own pad overrides the arm.
STALE_MS = 1000
EXECUTE_STEPS = 8  # steps of each predicted chunk run before predicting again, as play.py runs
                   # it (Agent's own 4 dithers on the arm); the page's STEPS PER PLAN changes it


class RunEnded(Exception):
    """Raised from inside the policy's loop to end a run: .reason is the run's result."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class GuardedEnv:
    """The env the policy steps, asking check() before every step whether to go on.
    recording (vla_server/recorder.py), if any, gets every step; it never blocks or raises."""

    def __init__(self, env, check, recording=None):
        self._env = env
        self._check = check
        self._recording = recording
        self.seen = (None, None)   # the newest (obs, info): what the policy acts on next
        self.steps = 0

    def observe(self):
        self.seen = self._env.observe()
        return self.seen

    def step(self, action):
        reason = self._check()
        if reason:
            raise RunEnded(reason)
        out = self._env.step(action)
        info = out[4]
        if self._recording is not None:
            self._recording.step(self.steps, *self.seen, action, info)
        self.seen = (out[0], info)
        self.steps += 1
        if max(info['frame_age_ms'], info['obs_age_ms']) > STALE_MS:
            raise RunEnded('lost marty')  # don't drive on a frozen picture or state
        # Someone homed the arm: that ends the command. main.py ignores our actions from then
        # on anyway (ControlLink.lock_out); this stops the policy and tells the page why.
        state = info['state']
        if state.get('homing') or self._env.client_name in (state.get('control') or {}).get('locked_out', ()):
            raise RunEnded('stopped: marty was sent home')
        return out

    def __getattr__(self, name):
        return getattr(self._env, name)


def run_command(agent, env, text, check, on_home=lambda: None, recording=None):
    """Run one command; returns (result, steps). Never raises.

    Homes after done or timeout; check() can end the homing too (STOP, lost marty)."""
    guarded = GuardedEnv(env, check, recording)
    result, steps = _run_guarded(agent, guarded, env, text, check, on_home)
    if recording is not None:
        recording.finish(result, steps, *guarded.seen)
    return result, steps


def _run_guarded(agent, guarded, env, text, check, on_home):
    try:
        obs, _ = guarded.observe()
        _, stop_at = agent.rollout(guarded, obs, text)
    except RunEnded as e:
        return e.reason, guarded.steps
    except Exception as e:  # no frames, a policy failure: must not take the server down
        traceback.print_exc()
        return f'error: {e}', guarded.steps
    on_home()
    try:
        reason = env.go_home(check)
    except Exception as e:  # e.g. marty cut mid-homing: the wait times out
        return f'error: homing: {e}', guarded.steps
    return reason or ('done' if stop_at is not None else 'timeout'), guarded.steps


def list_checkpoints(dirs):
    """Every .pth file in dirs, newest first: [{name, path, size, modified}]."""
    found = {}
    for d in dirs:
        d = os.path.expanduser(d)
        for name in (os.listdir(d) if os.path.isdir(d) else []):
            path = os.path.join(d, name)
            if name.endswith('.pth') and os.path.isfile(path):
                st = os.stat(path)
                found[path] = {'name': name, 'path': path, 'size': st.st_size, 'modified': st.st_mtime}
    return sorted(found.values(), key=lambda c: c['modified'], reverse=True)


def read_state(state_file):
    """What the server remembers between starts: {'checkpoint': path, 'execute_steps': n}."""
    try:
        with open(state_file) as f:
            state = json.load(f)
    except (OSError, ValueError, TypeError):
        return {}
    return state if isinstance(state, dict) else {}


def write_state(state_file, **changes):
    state = {**read_state(state_file), **changes}
    os.makedirs(os.path.dirname(state_file) or '.', exist_ok=True)
    with open(state_file + '.part', 'w') as f:
        json.dump(state, f)
    os.replace(state_file + '.part', state_file)


def is_steps(steps):
    return type(steps) is int and steps >= 1


def is_checkpoint(path):
    return isinstance(path, str) and path.endswith('.pth') and os.path.isfile(os.path.expanduser(path))


class VlaServer:
    """Answers inbox requests: checkin, run, stop, status. One command runs at a time.

    open_env(host) opens a MartyEnv to the host marty checked in from; it must not move the
    arm. The loader sets .agent once the policy is on the GPU (None means loading). marty
    is up while check-ins keep arriving; after checkin_timeout_s without one it is down,
    and a run in progress ends 'lost marty'. A check-in after that opens a fresh env.

    apply_checkpoint(path) loads a checkpoint's weights into the agent (raises if it can't);
    checkpoint_dirs are listed for the page; the last good load and the settings are kept in
    state_file. recorder (recorder.RunRecorder) saves every run; None saves none.
    """

    def __init__(self, open_env, clock=time.monotonic, checkin_timeout_s=6.0,
                 apply_checkpoint=None, checkpoint_dirs=(), state_file=None, recorder=None):
        self.agent = None
        self.recorder = recorder
        self.run_thread = None
        self.load_thread = None
        self._apply = apply_checkpoint
        self._dirs = list(checkpoint_dirs)
        self._state_file = state_file
        self._model = {'path': None, 'loading': None, 'error': None}
        steps = read_state(state_file).get('execute_steps')
        self._steps = steps if is_steps(steps) else EXECUTE_STEPS   # as set; see _execute_steps
        self._open_env = open_env
        self._clock = clock
        self._timeout = checkin_timeout_s
        self._lock = threading.Lock()
        self._host = None
        self._env = None             # replaced on every fresh check-in: a run on an older one is lost
        self._last_checkin = float('-inf')
        self._run = None             # the run in progress
        self._homing = False
        self._stop = False
        self._last = None
        self._next_id = 1

    def handle(self, request):
        kind = request.get('kind')
        handler = {'checkin': self._checkin, 'run': self._start_run, 'stop': self._stop_run,
                   'status': self._status, 'checkpoints': self._checkpoints,
                   'load': self._start_load, 'settings': self._settings}.get(kind)
        if handler is None:
            return {'ok': False, 'error': 'unknown request'}
        with self._lock:
            return handler(request)

    def set_agent(self, agent, checkpoint=None):
        """The policy is on the GPU; checkpoint names the weights it already has, if any."""
        with self._lock:
            self.agent = agent
            if checkpoint is not None:
                self._model = {'path': checkpoint, 'loading': None, 'error': None}

    def _marty_up(self):
        return self._clock() - self._last_checkin <= self._timeout

    def _checkin(self, request):
        host = request.get('host')
        if not isinstance(host, str) or not host:
            return {'ok': False, 'error': 'bad request'}
        if host != self._host or not self._marty_up():
            try:
                env = self._open_env(host)
            except Exception as e:  # a malformed host must not take the inbox down
                return {'ok': False, 'error': f'cannot reach {host}: {e}'}
            if self._env is not None and self._run is None:
                self._env.close()  # a running one is closed by its run when it ends
            self._env, self._host = env, host
            print(f"marty checked in from {host}", flush=True)
        self._last_checkin = self._clock()
        return {'ok': True}

    def _start_run(self, request):
        text = str(request.get('text', '')).strip()
        if not text:
            return {'ok': False, 'error': 'empty command'}
        if self.agent is None or self._model['loading']:
            return {'ok': False, 'error': 'loading'}
        if self._model['path'] is None:
            return {'ok': False, 'error': 'no model loaded'}
        if not self._marty_up():
            return {'ok': False, 'error': 'no marty'}
        if self._run is not None:
            return {'ok': False, 'error': 'busy'}
        steps = self._execute_steps()
        self.agent.execute_steps = steps   # loads are refused mid-run, so this agent runs it
        self._run = {'id': self._next_id, 'text': text, 'source': str(request.get('source', '')),
                     'execute_steps': steps, 'started': time.time(), 'steps': 0, 'result': None}
        self._next_id += 1
        self._stop = False
        recording = self._run['recording'] = self._start_recording()
        self.run_thread = threading.Thread(target=self._run_worker, args=(self._env, recording), daemon=True)
        self.run_thread.start()
        return {'ok': True, 'id': self._run['id']}

    def _start_recording(self):
        try:
            return self.recorder.start(self._run, self._model['path']) if self.recorder else None
        except Exception:  # the run matters more than its recording
            traceback.print_exc()
            return None

    def _execute_steps(self):
        """The setting, capped at what the loaded model predicts."""
        return min(self._steps, self.agent.chunk_size) if self.agent else self._steps

    def _settings(self, request):
        """Change a setting; every later run uses it, whoever starts it."""
        if self.agent is None or self._model['loading']:
            return {'ok': False, 'error': 'loading'}   # the limit is the loaded model's
        steps, chunk = request.get('execute_steps'), self.agent.chunk_size
        if not is_steps(steps) or steps > chunk:
            return {'ok': False, 'error': f'steps per plan must be 1-{chunk} for this model'}
        self._steps = steps
        if self._state_file:
            write_state(self._state_file, execute_steps=steps)
        return {'ok': True, 'execute_steps': steps}

    def _run_worker(self, env, recording=None):
        def check():
            with self._lock:
                if self._stop:
                    return 'stopped'
                if env is not self._env or not self._marty_up():
                    return 'lost marty'
                return None

        def on_home():
            with self._lock:
                self._homing = True

        print(f"RUN {self._run['id']}: {self._run['text']}", flush=True)
        result, steps = run_command(self.agent, env, self._run['text'], check, on_home,
                                    recording)  # never raises
        with self._lock:
            self._run.update(result=result, steps=steps)
            print(f"RUN {self._run['id']}: {result} after {steps} steps", flush=True)
            self._last, self._run, self._homing = self._run, None, False
            if env is not self._env:
                env.close()  # marty rebooted during the run

    def _checkpoints(self, request):
        return {'ok': True, 'checkpoints': list_checkpoints(self._dirs), 'loaded': self._model['path']}

    def _start_load(self, request):
        path = request.get('path')
        if not is_checkpoint(path):
            return {'ok': False, 'error': 'no such checkpoint'}
        if self.agent is None:
            return {'ok': False, 'error': 'loading'}
        if self._run is not None or self._model['loading']:
            return {'ok': False, 'error': 'busy'}
        path = os.path.expanduser(path)
        self._model = {**self._model, 'loading': path}
        self.load_thread = threading.Thread(target=self._load_worker, args=(path, self._model['path']),
                                            daemon=True)
        self.load_thread.start()
        return {'ok': True}

    def _load_worker(self, path, previous):
        print(f"LOAD {path}", flush=True)
        try:
            self._apply(path)
            loaded, error = path, None
        except Exception as e:
            traceback.print_exc()
            loaded, error = previous, f'{os.path.basename(path)}: {type(e).__name__}: {e}'
            if previous:  # a failed load can leave the weights half-written
                try:
                    self._apply(previous)
                except Exception:
                    traceback.print_exc()
                    loaded = None
        with self._lock:
            if loaded == path and self._state_file:
                write_state(self._state_file, checkpoint=path)
            self._model = {'path': loaded, 'loading': None, 'error': error}
        print(f"LOAD {path}: {error or 'ok'}", flush=True)

    def _stop_run(self, request):
        self._stop = True  # cleared when the next run starts
        return {'ok': True}

    def _status(self, request):
        state = ('loading' if self.agent is None or self._model['loading'] else 'idle' if self._run is None
                 else 'homing' if self._homing else 'running')
        return {'ok': True, 'marty': 'up' if self._marty_up() else 'down', 'state': state,
                'execute_steps': self._execute_steps(),
                'model': {**self._model, 'chunk_size': self.agent.chunk_size if self.agent else None},
                'run': self._public(self._run), 'last': self._public(self._last)}

    @staticmethod
    def _public(run):
        """A run as the page sees it, naming its recording (None if it couldn't be saved)."""
        if run is None:
            return None
        recording = run['recording']
        return {**run, 'recording': recording.name if recording and recording.saved else None}

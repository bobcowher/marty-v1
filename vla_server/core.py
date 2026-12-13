"""The VLA server's logic, with no network and no torch: tested with fakes.

A command runs the policy (marty-v1-vla's Agent.rollout) until it fires done or hits its
step limit, then homes. STOP, losing marty or a policy error end it where the arm is.
"""
import threading
import time

STALE_MS = 1000  # a frame or state this old means marty's camera or main.py stopped: end the run


class RunEnded(Exception):
    """Raised from inside the policy's loop to end a run: .reason is the run's result."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class GuardedEnv:
    """The env the policy steps, asking check() before every step whether to go on."""

    def __init__(self, env, check):
        self._env = env
        self._check = check
        self.steps = 0

    def step(self, action):
        reason = self._check()
        if reason:
            raise RunEnded(reason)
        out = self._env.step(action)
        self.steps += 1
        info = out[4]
        if max(info.get('frame_age_ms', 0), info.get('obs_age_ms', 0)) > STALE_MS:
            raise RunEnded('lost marty')  # don't drive on a frozen picture or state
        return out

    def __getattr__(self, name):
        return getattr(self._env, name)


def run_command(agent, env, text, check, on_home=lambda: None):
    """Run one command; returns (result, steps). Never raises.

    Homes after done or timeout; check() can end the homing too (STOP, lost marty)."""
    guarded = GuardedEnv(env, check)
    try:
        obs, _ = env.observe()
        _, stop_at = agent.rollout(guarded, obs, text)
    except RunEnded as e:
        return e.reason, guarded.steps
    except Exception as e:  # no frames, a policy failure: must not take the server down
        return f'error: {e}', guarded.steps
    on_home()
    try:
        reason = env.go_home(check)
    except Exception as e:  # e.g. marty cut mid-homing: the wait times out
        return f'error: homing: {e}', guarded.steps
    return reason or ('done' if stop_at is not None else 'timeout'), guarded.steps


class VlaServer:
    """Answers inbox requests: checkin, run, stop, status. One command runs at a time.

    open_env(host) opens a MartyEnv to the host marty checked in from; it must not move the
    arm. The loader sets .agent once the policy is on the GPU (None means loading). marty
    is up while check-ins keep arriving; after checkin_timeout_s without one it is down,
    and a run in progress ends 'lost marty'. A check-in after that opens a fresh env.
    """

    def __init__(self, open_env, clock=time.monotonic, checkin_timeout_s=6.0):
        self.agent = None
        self.run_thread = None
        self._open_env = open_env
        self._clock = clock
        self._timeout = checkin_timeout_s
        self._lock = threading.Lock()
        self._host = None
        self._env = None
        self._generation = 0       # bumped on every fresh env: a run from an older one is lost
        self._last_checkin = None
        self._state = 'idle'
        self._run = None
        self._last = None
        self._stop = False
        self._next_id = 1

    def handle(self, request):
        kind = request.get('kind')
        handler = {'checkin': self._checkin, 'run': self._start_run,
                   'stop': self._stop_run, 'status': self._status}.get(kind)
        if handler is None:
            return {'ok': False, 'error': 'unknown request'}
        with self._lock:
            return handler(request)

    def _marty_up(self):
        return self._last_checkin is not None and self._clock() - self._last_checkin <= self._timeout

    def _checkin(self, request):
        host = request.get('host')
        if not isinstance(host, str) or not host:
            return {'ok': False, 'error': 'bad request'}
        if self._env is None or host != self._host or not self._marty_up():
            try:
                env = self._open_env(host)
            except Exception as e:  # a malformed host must not take the inbox down
                return {'ok': False, 'error': f'cannot reach {host}: {e}'}
            if self._env is not None and self._state == 'idle':
                self._env.close()  # a running one is closed by its run when it ends
            self._env = env
            self._host = host
            self._generation += 1
            print(f"marty checked in from {host}", flush=True)
        self._last_checkin = self._clock()
        return {'ok': True}

    def _start_run(self, request):
        text = str(request.get('text', '')).strip()
        if not text:
            return {'ok': False, 'error': 'empty command'}
        if self.agent is None:
            return {'ok': False, 'error': 'loading'}
        if not self._marty_up():
            return {'ok': False, 'error': 'no marty'}
        if self._state != 'idle':
            return {'ok': False, 'error': 'busy'}
        self._run = {'id': self._next_id, 'text': text, 'source': str(request.get('source', '')),
                     'started': time.time(), 'steps': 0, 'result': None}
        self._next_id += 1
        self._stop = False
        self._state = 'running'
        env, generation = self._env, self._generation
        self.run_thread = threading.Thread(target=self._run_worker, args=(env, generation),
                                           daemon=True)
        self.run_thread.start()
        return {'ok': True, 'id': self._run['id']}

    def _run_worker(self, env, generation):
        def check():
            with self._lock:
                if self._stop:
                    return 'stopped'
                if generation != self._generation or not self._marty_up():
                    return 'lost marty'
                return None

        def on_home():
            with self._lock:
                self._state = 'homing'

        print(f"RUN {self._run['id']}: {self._run['text']}", flush=True)
        result, steps = run_command(self.agent, env, self._run['text'], check, on_home)  # never raises
        with self._lock:
            self._run.update(result=result, steps=steps)
            print(f"RUN {self._run['id']}: {result} after {steps} steps", flush=True)
            self._last, self._run = self._run, None
            self._state = 'idle'
            if env is not self._env:
                env.close()  # marty rebooted during the run

    def _stop_run(self, request):
        if self._state != 'idle':
            self._stop = True
        return {'ok': True}

    def _status(self, request):
        return {'ok': True, 'marty': 'up' if self._marty_up() else 'down',
                'state': 'loading' if self.agent is None else self._state,
                'run': dict(self._run) if self._run else None,
                'last': dict(self._last) if self._last else None}

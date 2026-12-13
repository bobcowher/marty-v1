"""The VLA server's logic, with no network and no torch: tested with fakes.

A command runs the policy (marty-v1-vla's Agent.rollout) until it fires done or hits its
step limit, then homes. STOP, losing marty or a policy error end it where the arm is.
"""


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
        return out

    def __getattr__(self, name):
        return getattr(self._env, name)


def run_command(agent, env, text, check, on_home=lambda: None):
    """Run one command; returns (result, steps). Homes only after done or timeout."""
    guarded = GuardedEnv(env, check)
    obs, _ = env.observe()
    try:
        _, stop_at = agent.rollout(guarded, obs, text)
    except RunEnded as e:
        return e.reason, guarded.steps
    except Exception as e:  # a policy failure must not take the server down
        return f'error: {e}', guarded.steps
    on_home()
    env.reset()
    return ('done' if stop_at is not None else 'timeout'), guarded.steps

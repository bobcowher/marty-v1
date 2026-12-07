"""Marty as a Gym env, plus what clients and main.py share (protocol, teleop mapping,
camera client). Importing this package pulls in neither gymnasium nor pygame, so main.py
can use marty_gym.teleop on the robot without them."""


def make_env(*args, **kwargs):
    from marty_gym.env import make_env as _make_env
    return _make_env(*args, **kwargs)

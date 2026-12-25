"""The sim backend: marty in MuJoCo, once a model exists.

Contract it has to meet so a policy can't tell it from LiveBackend (same methods:
send, hello, send_session, request_home, observe, homes_completed, homes_failed, state_age_s, close):

- Actions are main.py's: 6 values in -1..1, [base, shoulder, elbow, tilt, spinner,
  gripper], velocity-like. Map them to joint speed with core.robot's step-delay curve
  (step_delays_us / joint_speed_deg_s) and apply core.robot's soft limits.
- No command, no motion: an action is held 100 ms, then the joints stop.
- Observations: joint_pos in degrees from the same zeros as calibration, gripper 0..1;
  a wrist camera rendered at 640x360 RGB, JPEG-encoded like the C920's stream.
- request_home drives to JOINT_RANGES' home poses and bumps homes_completed.
"""


class SimBackend:

    def __init__(self, model=None, **_):
        raise NotImplementedError(
            "Marty has no MuJoCo model yet: export the URDF from SolidWorks, convert it to "
            "MJCF, then implement SimBackend (see marty_gym/sim.py's docstring for the contract)")

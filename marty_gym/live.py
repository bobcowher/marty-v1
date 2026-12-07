"""The live backend is marty_client.Marty (kept under its old name for MartyEnv users)."""
from marty_client.marty import Marty, Observation, decode_jpeg, joint_pos_from

LiveBackend = Marty

__all__ = ['LiveBackend', 'Observation', 'decode_jpeg', 'joint_pos_from']

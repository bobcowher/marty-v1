import numpy as np
import pygame
import time

# Logitech Dual Action. Back = 8 and Start = 9 are confirmed (main.py), so
# L2/R2 are 6/7, not the 7/8 an older 8BitDo comment had (2026-11-26).
GRIPPER_OPEN_BUTTON = 6   # L2
GRIPPER_CLOSE_BUTTON = 7  # R2

class Controller:
    def __init__(self, timeout=300, retry_interval=5):
        self.gripper_closed = None
        self.armed = False

        pygame.init()
        pygame.joystick.init()

        self.joystick = self._wait_for_joystick(timeout, retry_interval)

    def _wait_for_joystick(self, timeout, retry_interval):
        deadline = time.time() + timeout
        while True:
            pygame.joystick.quit()
            pygame.joystick.init()
            if pygame.joystick.get_count() > 0:
                joystick = pygame.joystick.Joystick(0)
                joystick.init()
                print(f"Joystick connected: {joystick.get_name()}")
                return joystick
            remaining = deadline - time.time()
            if remaining <= 0:
                raise RuntimeError("Timed out waiting for joystick after 5 minutes")
            print(f"No joystick found. Retrying in {retry_interval}s ({int(remaining)}s remaining)...")
            time.sleep(retry_interval)

    def debug_inputs(self):
        """Print all button and axis states for mapping."""
        for i in range(self.joystick.get_numbuttons()):
            if self.joystick.get_button(i):
                print(f"  button {i} pressed")
        for i in range(self.joystick.get_numaxes()):
            v = self.joystick.get_axis(i)
            if abs(v) > 0.1:
                print(f"  axis {i} = {v:.2f}")

    def get_action(self):
        """
        Map PlayStation controller input to the robot's action space.
        """
        action = np.zeros(6)  # [x, y, z, e0, e1, servo_step]

        action[0] = self.joystick.get_axis(0)  # Left stick horizontal - base rotation
        action[1] = self.joystick.get_axis(1)  # Left stick vertical   - shoulder
        action[4] = self.joystick.get_axis(2)  # Right stick horizontal 
        action[2] = self.joystick.get_axis(3)  # Right stick vertical  - elbow

        dead_zone = 0.15

        # Apply deadzone and remap to full range (analog axes only)
        dead_zone_indices = [0,1,2,4]
        signs = np.sign(action[dead_zone_indices])
        magnitudes = np.abs(action[dead_zone_indices])

        in_deadzone = magnitudes < dead_zone
        remapped = np.where(
            in_deadzone,
            0.0,
            (magnitudes - dead_zone) / (1 - dead_zone)
        )
        action[dead_zone_indices] = signs * remapped

        # Axes read a stale -1.0 until the first controller event arrives.
        # Ignore input until the sticks have reported centered once.
        if not self.armed:
            if np.all(action[dead_zone_indices] == 0):
                self.armed = True
                print("Sticks centered - controls live")
            return None

        # L1 (button 4) / R1 (button 5) on the Logitech Dual Action — wrist tilt (E0)
        l1 = self.joystick.get_button(4)
        r1 = self.joystick.get_button(5)
        action[3] = l1 - r1  # flipped back 2026-11-13 after the wrist motor swap

        # L2 / R2 — gripper, hold to move: R2 closes, L2 opens
        action[5] = (self.joystick.get_button(GRIPPER_CLOSE_BUTTON)
                     - self.joystick.get_button(GRIPPER_OPEN_BUTTON))

        if np.all(action == 0):
            action = None
        else:
            # Null out the weaker axis on left stick to prevent contamination
            if np.abs(action[0]) > np.abs(action[1]):
                action[1] = 0
            else:
                action[0] = 0
            
            if np.abs(action[2]) > np.abs(action[4]):
                action[4] = 0
            else:
                action[2] = 0

        return action

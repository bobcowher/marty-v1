import numpy as np

from core import controller
from core.calibration import Calibration
from core.dashboard_link import DashboardLink, handle, state
from core.robot import Arm
from voice.link import VoicePublisher

from core.controller import Controller
import pygame
import time

robot = Arm()

controller = Controller()

# Action is [x_speed, y_speed] in µs delay (smaller = faster, sign = direction)
# 500 µs = ~1000 steps/sec per motor
# action = np.array([500, 500])
print("Controller connected. Use left stick to move robot. Ctrl+C to exit.")

COMMAND_RATE_HZ = 50  # Send commands at 50Hz max
command_interval = 1.0 / COMMAND_RATE_HZ

# Logitech Dual Action, confirmed 2026-10-19
START_BUTTON = 9  # lock the zero of the joint picked on the dashboard
BACK_BUTTON = 8   # go home; cancels calibration in progress

calibration = Calibration(robot, say=VoicePublisher().say)
dashboard = DashboardLink()
STATE_EVERY = COMMAND_RATE_HZ // 5  # publish state at 5 Hz
loop_count = 0

homing = False

while True:
    loop_start = time.time()

    # Drain STATE every pass so the serial buffer never fills while sticks are idle
    robot.get_position()

    # Process pygame events (required for joystick to update)
    for event in pygame.event.get():
        if event.type == pygame.QUIT:  # SDL turns SIGTERM/SIGINT into QUIT
            robot.stop()
            raise SystemExit
        if event.type == pygame.JOYBUTTONDOWN:
            print(f"button {event.button} pressed")
            if event.button == START_BUTTON:
                homing = False
                calibration.press()
            elif event.button == BACK_BUTTON:
                if calibration.active:
                    calibration.cancel()
                else:
                    homing = True
                    print("HOME: going home")

    if dashboard.poll(lambda cmd: handle(cmd, calibration)):
        # Gripper homing blocked for seconds; presses made while waiting are
        # stale (a stale Start would lock a zero)
        pygame.event.clear(pygame.JOYBUTTONDOWN)
    if calibration.active and homing:
        homing = False  # calibrating a joint from the dashboard stops homing
        print("HOME: cancelled by calibration")
    loop_count += 1
    if loop_count % STATE_EVERY == 0:
        dashboard.publish(state(robot, calibration))

    action = controller.get_action()

    if action is not None:
        if homing:
            homing = False
            print("HOME: cancelled by stick input")
        print(action)
        robot.step(action)
    elif homing:
        home_action = robot.home_action()
        if home_action is None:
            homing = False
            robot.stop()
            print(f"HOME: done, joint_pos={robot.joint_pos()}")
        else:
            robot.step(home_action)

    # Rate limit to prevent flooding serial
    elapsed = time.time() - loop_start
    if elapsed < command_interval:
        time.sleep(command_interval - elapsed)





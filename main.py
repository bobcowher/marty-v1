import time

from pygame_controllers import Pad

from core.calibration import Calibration
from core.controller import action_from, on_disconnect, presses
from core.dashboard_link import DashboardLink, handle, state as dashboard_state
from core.robot import Arm
from voice.link import VoicePublisher

robot = Arm()

# Don't wait for a pad: the arm loop and dashboard run without one (arm still),
# and plugging one in later just works.
pad = Pad(wait=False)
print("Use the sticks to move the arm. Ctrl+C to exit.")

COMMAND_RATE_HZ = 50  # Send commands at 50Hz max
command_interval = 1.0 / COMMAND_RATE_HZ

# Start: lock the zero of the joint picked on the dashboard
# Back: go home; cancels calibration in progress

calibration = Calibration(robot, say=VoicePublisher().say)
dashboard = DashboardLink()
STATE_EVERY = COMMAND_RATE_HZ // 25  # publish state at 25 Hz
loop_count = 0

homing = False
was_connected = pad.connected

while True:
    loop_start = time.time()

    # Drain STATE every pass so the serial buffer never fills while sticks are idle
    robot.get_position()

    pad_state = pad.read()
    if pad.quit_requested:  # SDL turns SIGTERM/SIGINT into QUIT
        robot.stop()
        raise SystemExit

    if was_connected and not pad_state.connected:
        on_disconnect(robot, calibration)
        homing = False
    was_connected = pad_state.connected

    for name in presses(pad, pad_state):
        print(f"{name} pressed")
        if name == 'Start':
            homing = False
            calibration.press()
        elif name == 'Back':
            if calibration.active:
                calibration.cancel()
            else:
                homing = True
                print("HOME: going home")

    if dashboard.poll(lambda cmd: handle(cmd, calibration)):
        # Gripper homing blocked for seconds; presses made while waiting are
        # stale (a stale Start would lock a zero)
        pad.clear_presses()
    if calibration.active and homing:
        homing = False  # calibrating a joint from the dashboard stops homing
        print("HOME: cancelled by calibration")
    action = action_from(pad_state)
    sent = None  # what the arm got this loop (after limits), for the dashboard

    if action is not None:
        if homing:
            homing = False
            print("HOME: cancelled by stick input")
        print(action)
        robot.step(action)
        sent = robot.last_action
    elif homing and pad_state.ready:  # never home on a pad that isn't live
        home_action = robot.home_action()
        if home_action is None:
            homing = False
            robot.stop()
            print(f"HOME: done, joint_pos={robot.joint_pos()}")
        else:
            robot.step(home_action)
            sent = robot.last_action

    loop_count += 1
    if loop_count % STATE_EVERY == 0:
        dashboard.publish(dashboard_state(robot, calibration, pad_state, pad.name, sent, homing))

    # Rate limit to prevent flooding serial
    elapsed = time.time() - loop_start
    if elapsed < command_interval:
        time.sleep(command_interval - elapsed)





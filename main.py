import os
import time

# pygame opens the default audio output on init; that's marty's speaker (MAX98357A), which
# the voice service plays on. The pad needs no sound.
os.environ.setdefault('SDL_AUDIODRIVER', 'dummy')

from pygame_controllers import Pad

from core.bluetooth import Bluetooth
from core.bt_worker import BtWorker
from core.calibration import BASE_SLIP, Calibration
from core.control_link import ControlLink, arbitrate
from core.controller import action_from, on_disconnect, presses
from core.dashboard_link import DashboardLink, handle, state as dashboard_state
from core.poses import PoseMover, PoseStore, busy_reason, interruption
from core.robot import Arm
from core.sensor_watch import SensorWatch
from core.session import Session, start_error
from core.speaker import Speaker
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

voice = VoicePublisher()
calibration = Calibration(robot, say=voice.say)
mover = PoseMover(robot, PoseStore(), say=voice.say)  # client-requested moves to saved poses
dashboard = DashboardLink()
bt = BtWorker(Bluetooth())  # bluetoothctl on worker threads; the loop only reads snapshots
speaker = Speaker()  # volume; amixer on a thread
STATE_EVERY = 1  # publish state every loop (50 Hz): clients step at 20 Hz and want it fresh

# Clients (envs, recorders) on PULL 5560, and the demo-recording session
link = ControlLink()
session = Session()
watch = SensorWatch()  # a base reading that moves with the motor still blocks new demos
start_check = lambda: start_error(robot, link.clients(), link.gripper_required(), watch.slip)
home_requester = None  # client that asked for the current homing, None if the pad did
homes_completed = 0
homes_failed = 0      # homings that gave up short of home
home_error = None     # why the newest of those did
loop_count = 0

homing = False
# Powering marty on means someone pressed its switch, so home once the encoders read,
# without waiting for a live pad. Stick input still cancels it.
boot_home_pending = True
boot_homing = False
was_connected = pad.connected

while True:
    loop_start = time.time()

    # Drain STATE every pass so the serial buffer never fills while sticks are idle
    robot.get_position()
    if watch.update(robot.states_read, robot.position[0], robot.encoders[0],
                    robot.calibration.get(0, {}).get('zero_raw'), time.monotonic()):
        voice.say(BASE_SLIP)

    pad_state = pad.read()
    if boot_home_pending and robot.ready_to_home():
        boot_home_pending = False
        if not homing and not calibration.active:
            homing = boot_homing = True
            home_requester = None
            print("HOME: going home after boot")
    if not homing:
        boot_homing = False
    if pad.quit_requested:  # SDL turns SIGTERM/SIGINT into QUIT
        robot.stop()
        raise SystemExit

    if was_connected and not pad_state.connected:
        on_disconnect(robot, calibration)
        if mover.active:
            mover.stop("the robot's pad disconnected")
        if home_requester is None:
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
                home_requester = None
                print("HOME: going home")

    for msg in link.poll():
        if msg['kind'] == 'session':
            error = session.command(msg['command'], start_check)
            print(f"SESSION: {msg['client']} {msg['command']}" + (f" refused: {error}" if error else ''))
        elif msg['kind'] == 'home' and not calibration.active:
            homing = True
            home_requester = msg['client']
            print(f"HOME: going home for {home_requester}")
        elif msg['kind'] == 'pose':
            mover.start(msg, busy_reason(msg['client'], homing, calibration.active, session.phase, link.driver()))

    if dashboard.poll(lambda cmd: handle(cmd, calibration, session, start_check, bt=bt, speaker=speaker,
                                         mover=mover, watch=watch)):
        # Gripper homing blocked for seconds; presses made while waiting are
        # stale (a stale Start would lock a zero)
        pad.clear_presses()
    if calibration.active and homing:
        homing = False  # calibrating a joint from the dashboard stops homing
        print("HOME: cancelled by calibration")
    if homing:
        link.lock_out(keep=home_requester)
    sent = None  # what the arm got this loop (after limits), for the dashboard
    pad_action, client_action = action_from(pad_state), link.client_action()
    if mover.active:
        why = interruption(pad_action, homing, calibration.active, session.phase, client_action)
        if why:
            mover.stop(why)
            robot.stop()
    source, action = arbitrate(pad_action, homing, calibration.active, client_action, posing=mover.active)

    if source == 'pad':
        if homing:
            homing = False
            home_requester = None
            print("HOME: cancelled by stick input")
        print(action)
        robot.step(action)
        sent = robot.last_action
    elif source == 'homing':
        # Never home on a pad that isn't live, nor for a client that has gone quiet
        live = link.alive(home_requester) if home_requester else (pad_state.ready or boot_homing)
        if not live:
            if home_requester:
                homing = False
                home_requester = None
                robot.stop()
                print("HOME: stopped, the client that asked went quiet")
        else:
            home_action = robot.home_action()
            if home_action is None:
                homing = False
                home_requester = None
                robot.stop()
                if robot.home_error:
                    homes_failed += 1
                    home_error = robot.home_error
                    print(f"HOME: stopped, {home_error}, joint_pos={robot.joint_pos()}")
                else:
                    homes_completed += 1
                    print(f"HOME: done, joint_pos={robot.joint_pos()}")
            else:
                robot.step(home_action)
                sent = robot.last_action
    elif source == 'pose':
        pose_action = mover.step(link.alive(mover.client))
        if pose_action is None:  # about to start, there, or stopped short
            robot.stop()
        else:
            robot.step(pose_action)
            sent = robot.last_action
    elif source == 'client':
        if action.any():
            robot.step(action)
            sent = robot.last_action
        else:
            robot.stop()  # an all-zero action stops the arm at once
    if link.pop_link_stop():
        robot.stop()
        print("CONTROL: client went quiet mid-motion - arm stopped")

    loop_count += 1
    if loop_count % STATE_EVERY == 0:
        dashboard.publish(dashboard_state(robot, calibration, pad_state, pad.name, sent, homing,
                                          link=link, session=session, homes_completed=homes_completed,
                                          homes_failed=homes_failed, home_error=home_error,
                                          action_source=source if sent is not None else None, mover=mover, watch=watch))

    # Rate limit to prevent flooding serial
    elapsed = time.time() - loop_start
    if elapsed < command_interval:
        time.sleep(command_interval - elapsed)

"""Run the station: python -m station --robot marty.local  (or ./station.sh)

Serves the HUD on http://localhost:8090, drives marty from a pad, and records demos to
--root. The pad is the one on the machine showing the page (Chrome's Gamepad API), local
or not; the station never polls for USB pads itself (an SDL rescan froze lab's station
0.4 s every 5 s, 2026-12-14). Starts without a pad; plug one in any time.

It also relays marty (station/relay.py): programs on this machine, like the VLA server,
connect here as if it were marty, so marty's WiFi carries one camera stream. While marty
is up it checks in with the VLA server for it. --no-relay for a second station on one machine.
"""
import argparse
import os
import socket
import threading

from station.app import create_app
from station.browser_pad import BrowserPad
from vla_server.cli import DEFAULT_LAB, request
from station.control import ControlLoop, SnapshotPad, say
from station.links import TaskLinks
from station.recorder import DemoRecorder, git_commit
from station.runs import RunStore
from vla_server.checkin import address_toward, checkin_loop

CONTROL_HZ = 20
RUNS = '/var/lib/marty-vla/runs'   # where lab's VLA server keeps its recordings


def make_station(marty, pad=None, root='dataset', no_gripper=False, video_min_gap_s=0.0, robot='marty',
                 lab=None, runs=RUNS):
    """(Flask app, ControlLoop) on one Marty connection. The loop isn't started.
    lab: the VLA server's host:port for the RUN tab (None: the tab says no lab).
    runs: the folder the VLA server on this machine records its runs in.
    pad: a BrowserPad (the default: the page's pad drives, station/browser_pad.py)."""
    from marty_gym.env import MartyEnv
    import marty_v1_data
    from marty_v1_data import Dataset
    pad = SnapshotPad(BrowserPad() if pad is None else pad)
    env = MartyEnv(marty, control_hz=CONTROL_HZ)
    links = TaskLinks(root)

    def swap_task(task):
        other = links.partner(task)
        if other is None:
            raise RuntimeError("no task is linked to this one")
        reply = marty.command({'cmd': 'set_task', 'task': other}, 1.0)
        if not reply.get('ok'):
            raise RuntimeError(reply.get('error') or 'marty refused the task')
        return other

    recorder = DemoRecorder(env, pad, root=root, no_gripper=no_gripper, swap_task=swap_task,
                            data_commit=git_commit(os.path.dirname(marty_v1_data.__file__)))

    dataset = Dataset(root)  # one, so its summary cache lasts the session

    def rename(task, description):
        if recorder.mode != 'idle':  # a demo being recorded or reviewed saves into its task's folder
            raise RuntimeError("a demo is in progress: keep or discard it first")
        result = dataset.rename_task(task, description)
        try:
            links.rename(task, description)
        except (OSError, ValueError) as e:  # the demos are renamed: don't report that as failed
            say(f"Renamed {task}, but its link wasn't updated: {e}")
        return result

    app = create_app(marty, pad_info=pad.info, video_min_gap_s=video_min_gap_s,
                     stats=dataset.summary, rename=rename, links=links, runs=RunStore(runs),
                     get_phrases=dataset.phrases, set_phrases=dataset.set_phrases,
                     vla=(lambda msg: request(lab, msg)) if lab else None, set_mode=recorder.set_mode,
                     home=recorder.request_home, go_pose=recorder.request_pose, pose_progress=recorder.pose_progress,
                     pad_update=getattr(pad, 'update', None))
    return app, ControlLoop(recorder, hz=CONTROL_HZ, robot=robot)


MARTY_UP_S = 2.0  # marty counts as up while its newest state is younger than this


def on_this_machine(lab, resolve=socket.gethostbyname, mine=address_toward):
    """Whether the VLA server at lab ("host:port") runs on this machine."""
    try:
        ip = resolve(lab.rsplit(':', 1)[0])
        return ip.startswith('127.') or ip == mine(lab)
    except OSError:
        return False


def start_relay(marty, robot, lab, relay_cls=None, checkin=checkin_loop, here=on_this_machine):
    """Serve marty's ports here (MartyRelay) and check in for marty while it's up, when the
    VLA server at lab is on this machine. Only one station may: the VLA server reopens its
    marty link whenever the checked-in name changes, and a desktop station and lab's would
    take turns. Relaying is only worth it beside the VLA server anyway."""
    import zmq
    if relay_cls is None:
        from station.relay import MartyRelay as relay_cls
    try:
        relay = relay_cls(marty, robot)
    except zmq.ZMQError as e:
        raise SystemExit(f"marty's ports (5557-5560) are taken on this machine ({e}): "
                         "another station? Run with --no-relay") from None
    relay.start()
    if lab and here(lab):
        threading.Thread(target=checkin, args=(lab, '127.0.0.1'), daemon=True,
                         kwargs={'up': lambda: marty.state_age_s() < MARTY_UP_S, 'log': say}).start()
    return relay


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--robot', default='marty.local', help="marty's host name or address")
    parser.add_argument('--port', type=int, default=8090, help="web page port on this machine")
    parser.add_argument('--root', default='dataset', help="where demo shards go")
    parser.add_argument('--no-gripper', action='store_true', help="the gripper is out: its action stays 0")
    parser.add_argument('--lab', default=DEFAULT_LAB, help="the VLA server (host:port) for the RUN tab")
    parser.add_argument('--runs', default=RUNS, help="the VLA server's recordings folder (only read)")
    parser.add_argument('--no-relay', action='store_true',
                        help="don't serve marty's ports here (a second station on this machine)")
    parser.add_argument('--video-fps', type=float, default=0,
                        help="cap the page's video (0 = every frame; ~10 when running on marty)")
    args = parser.parse_args()

    from marty_client import Marty

    marty = Marty(args.robot, role='station')
    app, loop = make_station(marty, root=args.root, no_gripper=args.no_gripper,
                             video_min_gap_s=1.0 / args.video_fps if args.video_fps else 0.0,
                             robot=args.robot, lab=args.lab, runs=args.runs)
    relay = None if args.no_relay else start_relay(marty, args.robot, args.lab)
    loop.start()
    print(f"Station for {args.robot}: http://localhost:{args.port}"
          + ("" if relay is None else ", relaying marty's ports here"))
    try:
        app.run(host='0.0.0.0', port=args.port, threaded=True)
    finally:
        loop.stop()
        if relay is not None:
            relay.close()
        marty.close()


if __name__ == '__main__':
    main()

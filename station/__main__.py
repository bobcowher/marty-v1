"""Run the station: python -m station --robot marty.local  (or ./station.sh)

Serves the HUD on http://localhost:8090, drives marty from a pad, and records demos to
--root. The pad is one plugged into this machine or, when none is, one on the machine
showing the page (Chrome's Gamepad API; --no-usb-pad to use only that). Starts without
a pad (the page still works); plug one in any time.
"""
import argparse
import os

from station.app import create_app
from station.browser_pad import BrowserPad, PadSwitch
from vla_server.cli import DEFAULT_LAB, request
from station.control import ControlLoop, SnapshotPad
from station.recorder import DemoRecorder, git_commit

CONTROL_HZ = 20


def make_station(marty, pad, root='dataset', no_gripper=False, video_min_gap_s=0.0, robot='marty',
                 lab=None, browser_pad=None):
    """(Flask app, ControlLoop) on one Marty connection. The loop isn't started.
    lab: the VLA server's host:port for the RUN tab (None: the tab says no lab).
    pad: the USB pad, or None. browser_pad: a BrowserPad, so the page's pad can drive
    (station/browser_pad.py); the USB pad wins while it is plugged in."""
    from marty_gym.env import MartyEnv
    import marty_v1_data
    from marty_v1_data import Dataset
    switch = PadSwitch(pad, browser_pad) if browser_pad is not None else None
    pad = SnapshotPad(switch or pad)
    env = MartyEnv(marty, control_hz=CONTROL_HZ)
    recorder = DemoRecorder(env, pad, root=root, no_gripper=no_gripper,
                            data_commit=git_commit(os.path.dirname(marty_v1_data.__file__)))

    dataset = Dataset(root)  # one, so its summary cache lasts the session

    def rename(task, description):
        if recorder.mode != 'idle':  # a demo being recorded or reviewed saves into its task's folder
            raise RuntimeError("a demo is in progress: keep or discard it first")
        return dataset.rename_task(task, description)

    app = create_app(marty, pad_info=pad.info, video_min_gap_s=video_min_gap_s,
                     stats=dataset.summary, rename=rename,
                     get_phrases=dataset.phrases, set_phrases=dataset.set_phrases,
                     vla=(lambda msg: request(lab, msg)) if lab else None, set_mode=recorder.set_mode,
                     home=recorder.request_home, pad_update=switch.update if switch else None)
    return app, ControlLoop(recorder, hz=CONTROL_HZ, robot=robot)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--robot', default='marty.local', help="marty's host name or address")
    parser.add_argument('--port', type=int, default=8090, help="web page port on this machine")
    parser.add_argument('--root', default='dataset', help="where demo shards go")
    parser.add_argument('--no-gripper', action='store_true', help="the gripper is out: its action stays 0")
    parser.add_argument('--lab', default=DEFAULT_LAB, help="the VLA server (host:port) for the RUN tab")
    parser.add_argument('--no-usb-pad', action='store_true',
                        help="ignore pads plugged into this machine: only a browser's pad drives")
    parser.add_argument('--video-fps', type=float, default=0,
                        help="cap the page's video (0 = every frame; ~10 when running on marty)")
    args = parser.parse_args()

    os.environ.setdefault('SDL_VIDEODRIVER', 'dummy')  # the pad needs no window
    os.environ.setdefault('SDL_NO_SIGNAL_HANDLERS', '1')  # else SDL eats Ctrl+C and SIGTERM
    from pygame_controllers import Pad
    from marty_client import Marty

    marty = Marty(args.robot, role='station')
    pad = None if args.no_usb_pad else Pad(wait=False)
    app, loop = make_station(marty, pad, root=args.root, no_gripper=args.no_gripper, browser_pad=BrowserPad(),
                             video_min_gap_s=1.0 / args.video_fps if args.video_fps else 0.0,
                             robot=args.robot, lab=args.lab)
    loop.start()
    print(f"Station for {args.robot}: http://localhost:{args.port}")
    try:
        app.run(host='0.0.0.0', port=args.port, threaded=True)
    finally:
        loop.stop()
        marty.close()


if __name__ == '__main__':
    main()

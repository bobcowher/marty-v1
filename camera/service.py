"""Marty's camera service: owns the camera, publishes every frame.

Runs as its own systemd service (marty-camera). Each frame goes out on ZMQ PUB
5559 as [JSON header, JPEG bytes]: the camera's JPEG re-encoded at JPEG_QUALITY.
The C920's own JPEGs are ~94 KiB at 640x360; at 30 fps that is 3.3 MB/s per
subscriber, more than marty's 2.4 GHz Wi-Fi carries next to control traffic
(2026-12-06). Quality 80 is ~31 KiB for ~4 ms of Pi CPU per frame.
Consumers (a recorder, a policy, the dashboard) use camera/client.py.

    python -m camera.service

Settings are fixed for training: 640x480 @ 30 fps, autofocus off (FOCUS),
frame rate held at 30 in dim light, exposure and gain fixed (EXPOSURE, GAIN). Auto white balance
stays on.
"""
import glob
import io
import subprocess
import time

from PIL import Image

import zmq

from camera.client import PORT, Frame, encode

WIDTH, HEIGHT, FPS = 640, 360, 30  # 16:9 is the full sensor width; 4:3 modes crop the sides
FOCUS = 0  # focus_absolute with autofocus off: 0 = far; set by eye for the arm's workspace
# Manual exposure: with the camera on the wrist, a dark cube filling the frame drove auto exposure
# to max gain (255) and blew out a third of the desk (2026-12-11). 333 (x100 us) is the longest
# exposure at 30 fps; gain 100 picked by eye with Robert. Retune if the room's lighting changes.
# Set at stream start the C920 holds exposure at 312, not 333 (6% darker, same every restart).
EXPOSURE = 333
GAIN = 100
RETRY_S = 2.0
JPEG_QUALITY = 80


def reencode_jpeg(jpeg, quality=JPEG_QUALITY):
    """The frame as a smaller JPEG; a frame that won't decode goes out as it came."""
    try:
        out = io.BytesIO()
        Image.open(io.BytesIO(jpeg)).convert('RGB').save(out, 'JPEG', quality=quality)
        return out.getvalue()
    except Exception:
        return jpeg


def find_device():
    """The C920 by its stable name, so a re-plug can't move it to another /dev/videoN."""
    matches = sorted(glob.glob('/dev/v4l/by-id/*C920*-video-index0'))
    return matches[0] if matches else '/dev/video0'


def apply_settings(device):
    """Fixed camera settings, so training data doesn't drift with the camera's auto modes."""
    # Autofocus / auto exposure have to be off before the camera accepts manual values, so two calls
    for controls in ("focus_automatic_continuous=0,exposure_dynamic_framerate=0,auto_exposure=1",
                     f"focus_absolute={FOCUS},exposure_time_absolute={EXPOSURE},gain={GAIN}"):
        r = subprocess.run(['v4l2-ctl', '-d', device, '-c', controls], capture_output=True, text=True)
        print(f"Camera settings on {device}: {controls}" + (f" (v4l2-ctl: {r.stderr.strip()})" if r.returncode else ""))


def linuxpy_source(device, width=WIDTH, height=HEIGHT, fps=FPS):
    """open_source() for run(): opens the camera (OSError if it's missing) and yields
    (jpeg, width, height) per frame."""
    from linuxpy.video.device import Device, VideoCapture

    def open_source():
        dev = Device(device)
        dev.open()
        capture = VideoCapture(dev)
        capture.set_format(width, height, 'MJPG')
        capture.set_fps(fps)

        def frames():
            try:
                with capture:
                    applied = False
                    for f in capture:
                        if not applied:  # starting the stream resets exposure and gain: set them after
                            apply_settings(device)
                            applied = True
                        yield bytes(f.data), f.width, f.height
            finally:
                dev.close()
        return frames()
    return open_source


class CameraPublisher:

    def __init__(self, port=PORT):
        """Port 0 binds a random local port (for tests); see addr."""
        self.sock = zmq.Context.instance().socket(zmq.PUB)
        self.sock.setsockopt(zmq.SNDHWM, 2)  # a slow subscriber drops frames instead of queueing them
        self.sock.setsockopt(zmq.LINGER, 0)
        if port == 0:
            self.addr = f"tcp://127.0.0.1:{self.sock.bind_to_random_port('tcp://127.0.0.1')}"
        else:
            self.sock.bind(f"tcp://*:{port}")
            self.addr = f"tcp://localhost:{port}"

    def publish(self, frame):
        try:
            self.sock.send_multipart(encode(frame), flags=zmq.NOBLOCK)
        except zmq.Again:
            pass  # never wait on a subscriber


def run(open_source, publisher, sleep=time.sleep, clock=time.monotonic, retry_s=RETRY_S,
        max_frames=None, device='', reencode=None):
    """Publish frames forever; if the camera is missing or drops out, retry every retry_s.

    max_frames stops after that many (for tests). reencode(jpeg) -> jpeg, if given,
    is applied to every frame before it goes out.
    """
    seq = 0
    while True:
        try:
            for jpeg, width, height in open_source():
                if reencode is not None:
                    jpeg = reencode(jpeg)
                publisher.publish(Frame(seq=seq, t=clock(), width=width, height=height, jpeg=jpeg, device=device))
                seq += 1
                if max_frames is not None and seq >= max_frames:
                    return
            raise OSError("camera stream ended")
        except OSError as e:
            print(f"Camera: {e} - retrying in {retry_s:.0f}s")
            sleep(retry_s)


if __name__ == "__main__":
    device = find_device()
    print(f"Camera service: {device} {WIDTH}x{HEIGHT} @ {FPS} fps on port {PORT}")
    run(linuxpy_source(device), CameraPublisher(), device=device, reencode=reencode_jpeg)

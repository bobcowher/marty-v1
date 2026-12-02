"""Reading marty's camera frames: for recorders and policies first, the dashboard second.

The camera service (camera/service.py) publishes every frame on ZMQ as two
parts: a JSON header and the JPEG bytes exactly as the camera sent them.

    from camera.client import CameraClient
    cam = CameraClient("tcp://marty.local:5559")
    frame = cam.latest()            # newest frame, or None after the timeout
    for frame in cam.frames():      # every frame in order (a recorder)
        frame.seq, frame.t          # t is time.monotonic() on marty, the same
        frame.image()               # clock as main.py's state['t']; RGB array

A gap in seq means frames were dropped (a slow reader never slows the camera).
"""
import io
import json
from dataclasses import dataclass

import numpy as np
import zmq

PORT = 5559


@dataclass
class Frame:
    seq: int
    t: float        # time.monotonic() on marty when the frame was dequeued
    width: int
    height: int
    jpeg: bytes
    device: str = ''

    def image(self):
        """The frame as an H x W x 3 uint8 RGB array. ValueError if the bytes aren't an image."""
        from PIL import Image, UnidentifiedImageError  # only consumers that decode need Pillow
        try:
            with Image.open(io.BytesIO(self.jpeg)) as img:
                return np.asarray(img.convert('RGB'))
        except (UnidentifiedImageError, OSError) as e:
            raise ValueError(f"frame {self.seq} is not a readable image: {e}") from e


def encode(frame):
    header = {'seq': frame.seq, 't': frame.t, 'width': frame.width, 'height': frame.height,
              'format': 'jpeg', 'device': frame.device}
    return [json.dumps(header).encode(), frame.jpeg]


def decode(parts):
    header = json.loads(parts[0])
    return Frame(seq=header['seq'], t=header['t'], width=header['width'], height=header['height'],
                 jpeg=bytes(parts[1]), device=header.get('device', ''))


class CameraClient:

    def __init__(self, addr=f"tcp://localhost:{PORT}"):
        self.sock = zmq.Context.instance().socket(zmq.SUB)
        self.sock.setsockopt(zmq.SUBSCRIBE, b'')
        self.sock.setsockopt(zmq.LINGER, 0)
        self.sock.connect(addr)

    def latest(self, timeout=1.0):
        """The newest frame: everything queued is drained and only the last kept."""
        if not self.sock.poll(int(timeout * 1000)):
            return None
        parts = self.sock.recv_multipart()
        while self.sock.poll(0):
            parts = self.sock.recv_multipart()
        return decode(parts)

    def frames(self, timeout=None):
        """Every frame in order. Stops after `timeout` seconds without one (None = never)."""
        wait = -1 if timeout is None else int(timeout * 1000)
        while self.sock.poll(wait):
            yield decode(self.sock.recv_multipart())

    def close(self):
        self.sock.close(0)

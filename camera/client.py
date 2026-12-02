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
import threading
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
    """Use either latest() (a policy: the newest frame) or frames() (a recorder: every
    frame in order) on one client, not both."""

    def __init__(self, addr=f"tcp://localhost:{PORT}"):
        self.sock = zmq.Context.instance().socket(zmq.SUB)
        self.sock.setsockopt(zmq.SUBSCRIBE, b'')
        self.sock.setsockopt(zmq.LINGER, 0)
        self.sock.connect(addr)
        self._reader = None
        self._newest = None
        self._returned = None
        self._arrived = threading.Condition()
        self._stop = threading.Event()

    def latest(self, timeout=1.0):
        """The newest frame not returned before, waiting up to `timeout` s; None if none.
        A background thread keeps reading, so frames never pile up between calls."""
        if self._reader is None:
            self._reader = threading.Thread(target=self._keep_newest, daemon=True)
            self._reader.start()
        with self._arrived:
            self._arrived.wait_for(lambda: self._newest is not self._returned, timeout)
            if self._newest is self._returned:
                return None
            self._returned = self._newest
            return self._newest

    def _keep_newest(self):
        while not self._stop.is_set():
            if self.sock.poll(100):
                frame = decode(self.sock.recv_multipart())
                with self._arrived:
                    self._newest = frame
                    self._arrived.notify_all()

    def frames(self, timeout=None):
        """Every frame in order. Stops after `timeout` seconds without one (None = never).
        Frames not read yet queue up (about 1000 before the camera's are dropped)."""
        if self._reader is not None:
            raise RuntimeError("this client is in latest() mode; use another for frames()")
        wait = -1 if timeout is None else int(timeout * 1000)
        while self.sock.poll(wait):
            yield decode(self.sock.recv_multipart())

    def close(self):
        self._stop.set()
        if self._reader is not None:
            self._reader.join()
        self.sock.close(0)

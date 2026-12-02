import io
import time

import numpy as np
import pytest
import zmq
from PIL import Image

from camera.client import CameraClient, Frame, decode, encode


def jpeg(w=8, h=6, color=(200, 30, 10)):
    buf = io.BytesIO()
    Image.new('RGB', (w, h), color).save(buf, format='JPEG')
    return buf.getvalue()


@pytest.fixture
def pub():
    sock = zmq.Context.instance().socket(zmq.PUB)
    port = sock.bind_to_random_port('tcp://127.0.0.1')
    yield sock, f"tcp://127.0.0.1:{port}"
    sock.close(0)


def frame(seq, data=b'x'):
    return Frame(seq=seq, t=1000.0 + seq / 30, width=640, height=480, jpeg=data, device='/dev/video0')


def connected(sock, addr):
    """A client that has finished subscribing (ZMQ drops messages sent before that)."""
    client = CameraClient(addr)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        sock.send_multipart(encode(frame(-1)))
        if client.latest(timeout=0.05) is not None:
            return client
    pytest.fail("client never connected")


def test_frame_round_trips_through_encode_decode():
    f = frame(7, jpeg())
    assert decode(encode(f)) == f


def test_latest_returns_newest_after_burst(pub):
    sock, addr = pub
    client = connected(sock, addr)
    for seq in range(5):
        sock.send_multipart(encode(frame(seq)))
    time.sleep(0.1)
    assert client.latest(timeout=1.0).seq == 4


def test_frames_yields_in_order_with_gaps_visible(pub):
    sock, addr = pub
    client = connected(sock, addr)
    for seq in (10, 11, 13):
        sock.send_multipart(encode(frame(seq)))
    got = []
    for f in client.frames(timeout=1.0):
        got.append(f.seq)
        if len(got) == 3:
            break
    assert got == [10, 11, 13]


def test_latest_times_out_with_no_publisher():
    client = CameraClient('tcp://127.0.0.1:1')
    start = time.monotonic()
    assert client.latest(timeout=0.3) is None
    assert time.monotonic() - start < 1.0


def test_image_decodes_jpeg():
    img = frame(0, jpeg(8, 6)).image()
    assert img.shape == (6, 8, 3) and img.dtype == np.uint8
    assert img[3, 4, 0] > 150  # red survives


def test_image_rejects_bad_bytes():
    with pytest.raises(ValueError):
        frame(0, b'not a jpeg').image()

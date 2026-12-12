import time

import camera.service as service

import zmq

from camera.client import CameraClient
from camera.service import CameraPublisher, run


class Recorder:
    def __init__(self):
        self.frames = []

    def publish(self, frame):
        self.frames.append(frame)


def fake_source(n, fail_first=0):
    """open_source() that raises OSError fail_first times, then yields n frames."""
    calls = {'n': 0}

    def open_source():
        calls['n'] += 1
        if calls['n'] <= fail_first:
            raise OSError("No such device")
        return ((b'\xff\xd8jpeg%d' % i, 640, 480) for i in range(n))
    return open_source


def test_run_publishes_frames_with_increasing_seq_and_time():
    rec = Recorder()
    ticks = iter(range(100))
    run(fake_source(3), rec, sleep=lambda s: None, clock=lambda: next(ticks) / 30, max_frames=3)
    assert [f.seq for f in rec.frames] == [0, 1, 2]
    assert rec.frames[0].t < rec.frames[1].t < rec.frames[2].t
    assert (rec.frames[0].width, rec.frames[0].height) == (640, 480)
    assert rec.frames[2].jpeg == b'\xff\xd8jpeg2'


def test_run_retries_when_camera_missing():
    rec, slept = Recorder(), []
    run(fake_source(2, fail_first=2), rec, sleep=slept.append, max_frames=2)
    assert slept == [2.0, 2.0]
    assert [f.seq for f in rec.frames] == [0, 1]


def test_publish_never_blocks_on_a_stuck_subscriber():
    pub = CameraPublisher(port=0)
    stuck = CameraClient(pub.addr)  # connected, never reads
    time.sleep(0.2)
    start = time.monotonic()
    run(fake_source(100), pub, sleep=lambda s: None, max_frames=100)
    assert time.monotonic() - start < 1.0
    stuck.close()


def _camera_like_jpeg():
    """A noisy 640x360 frame at near-max quality, like the C920's own JPEGs."""
    import io
    import numpy as np
    from PIL import Image
    rng = np.random.default_rng(0)
    img = (rng.integers(0, 40, (360, 640, 3)) + np.linspace(0, 200, 640)[None, :, None]).astype(np.uint8)
    b = io.BytesIO()
    Image.fromarray(img).save(b, 'JPEG', quality=97)
    return b.getvalue()


def test_reencode_shrinks_the_frame_and_keeps_its_size():
    import io
    from PIL import Image
    from camera.service import reencode_jpeg
    original = _camera_like_jpeg()
    smaller = reencode_jpeg(original)
    assert len(smaller) < len(original) / 2
    assert Image.open(io.BytesIO(smaller)).size == (640, 360)


def test_reencode_passes_a_broken_frame_through():
    from camera.service import reencode_jpeg
    assert reencode_jpeg(b'\xff\xd8not a jpeg') == b'\xff\xd8not a jpeg'


def test_run_reencodes_each_frame_when_asked():
    rec = Recorder()
    run(fake_source(2), rec, sleep=lambda s: None, max_frames=2, reencode=lambda j: j + b'!')
    assert [f.jpeg for f in rec.frames] == [b'\xff\xd8jpeg0!', b'\xff\xd8jpeg1!']


# ---- Fixed camera settings ----


def run_settings(monkeypatch):
    calls = []

    class Done:
        returncode, stderr = 0, ''

    def fake_run(cmd, **kw):
        calls.append(cmd[cmd.index('-c') + 1])
        return Done()
    monkeypatch.setattr(service.subprocess, 'run', fake_run)
    service.apply_settings('/dev/video0')
    return calls


def test_exposure_and_gain_are_fixed_after_manual_mode_is_on(monkeypatch):
    # A dark object filling the frame made auto exposure max out gain and blow out the desk
    # (2026-12-11); the C920 ignores exposure_time_absolute until auto_exposure is manual
    calls = run_settings(monkeypatch)
    manual = next(i for i, c in enumerate(calls) if 'auto_exposure=1' in c)
    fixed = next(i for i, c in enumerate(calls) if f'exposure_time_absolute={service.EXPOSURE}' in c)
    assert manual < fixed
    assert f'gain={service.GAIN}' in calls[fixed]
    assert (service.EXPOSURE, service.GAIN) == (333, 100)


def test_focus_is_still_set_after_autofocus_is_off(monkeypatch):
    calls = run_settings(monkeypatch)
    off = next(i for i, c in enumerate(calls) if 'focus_automatic_continuous=0' in c)
    focus = next(i for i, c in enumerate(calls) if f'focus_absolute={service.FOCUS}' in c)
    assert focus > off


def test_settings_are_applied_once_the_stream_is_running(monkeypatch):
    # Starting the C920's stream resets exposure and gain: settings applied before it
    # came back as 312 / 255 after a restart (2026-12-11)
    import sys
    import types
    events = []

    class Device:
        def __init__(self, path): pass
        def open(self): pass
        def close(self): pass

    class VideoCapture:
        def __init__(self, dev): pass
        def set_format(self, *a): events.append('format')
        def set_fps(self, fps): pass
        def __enter__(self): events.append('stream on'); return self
        def __exit__(self, *a): pass
        def __iter__(self):
            for _ in range(3):
                yield types.SimpleNamespace(data=b'jpeg', width=640, height=360)

    monkeypatch.setitem(sys.modules, 'linuxpy.video.device', types.SimpleNamespace(Device=Device, VideoCapture=VideoCapture))
    monkeypatch.setattr(service, 'apply_settings', lambda device: events.append('settings'))
    frames = list(service.linuxpy_source('/dev/video0')())
    assert len(frames) == 3
    assert events.count('settings') == 1
    assert events.index('settings') > events.index('stream on')

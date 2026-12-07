import json
import threading
import time

import pytest
import zmq

from dashboard.app import create_app


@pytest.fixture
def peer():
    """A stand-in for main.py: PUB of state and a REP that answers ok."""
    ctx = zmq.Context.instance()
    pub = ctx.socket(zmq.PUB)
    pub_port = pub.bind_to_random_port('tcp://127.0.0.1')
    rep = ctx.socket(zmq.REP)
    rep_port = rep.bind_to_random_port('tcp://127.0.0.1')
    received = []
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            if rep.poll(20):
                received.append(rep.recv_json())
                rep.send_json({'ok': True})

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    yield pub, f"tcp://127.0.0.1:{pub_port}", f"tcp://127.0.0.1:{rep_port}", received
    stop.set()
    t.join()
    pub.close(0)
    rep.close(0)


def wait_for_state(client, pub, payload):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        pub.send_json(payload)
        r = client.get('/api/state')
        if r.status_code == 200:
            return r
        time.sleep(0.05)
    pytest.fail("state never arrived")


def test_state_is_503_before_main_py_publishes(peer):
    _, sub_addr, req_addr, _ = peer
    client = create_app(sub_addr, req_addr).test_client()
    r = client.get('/api/state')
    assert r.status_code == 503
    assert r.get_json() == {'error': 'no state from main.py'}


def test_state_returns_latest_published(peer):
    pub, sub_addr, req_addr, _ = peer
    client = create_app(sub_addr, req_addr).test_client()
    r = wait_for_state(client, pub, {'calibrating': None, 'message': 'hi'})
    assert r.get_json()['message'] == 'hi'


def test_calibrate_forwards_to_main_py(peer):
    _, sub_addr, req_addr, received = peer
    client = create_app(sub_addr, req_addr).test_client()
    r = client.post('/api/calibrate/2')
    assert r.status_code == 200 and r.get_json() == {'ok': True}
    assert received == [{'cmd': 'calibrate', 'joint': 2}]
    client.post('/api/cancel')
    client.post('/api/home_gripper')
    assert received[1:] == [{'cmd': 'cancel'}, {'cmd': 'home_gripper'}]


def test_command_times_out_when_main_py_is_down():
    client = create_app('tcp://127.0.0.1:1', 'tcp://127.0.0.1:1', req_timeout_ms=100).test_client()
    r = client.post('/api/cancel')
    assert r.status_code == 504
    assert r.get_json() == {'ok': False, 'error': 'main.py not responding'}
    # The REQ socket was replaced, so the next command times out too instead of raising
    assert client.post('/api/cancel').status_code == 504


def test_page_is_served(peer):
    _, sub_addr, req_addr, _ = peer
    client = create_app(sub_addr, req_addr).test_client()
    r = client.get('/')
    assert r.status_code == 200 and b'/static/hud.js' in r.data and b'/static/hud.css' in r.data
    assert client.get('/static/hud.js').status_code == 200
    assert client.get('/static/hud.css').status_code == 200


def test_command_while_another_is_in_flight_is_refused(peer):
    pub, sub_addr, _, _ = peer
    # A REP that never answers stands in for main.py blocked in gripper homing
    ctx = zmq.Context.instance()
    slow = ctx.socket(zmq.REP)
    port = slow.bind_to_random_port('tcp://127.0.0.1')
    app = create_app(sub_addr, f"tcp://127.0.0.1:{port}", req_timeout_ms=100, home_timeout_ms=1500)
    results = {}

    def homing():
        results['home'] = app.test_client().post('/api/home_gripper').status_code

    t = threading.Thread(target=homing, daemon=True)
    t.start()
    time.sleep(0.2)
    r = app.test_client().post('/api/calibrate/1')
    assert r.status_code == 409
    assert r.get_json() == {'ok': False, 'error': 'busy: another command is running'}
    t.join()
    slow.close(0)


def test_stream_sends_published_state(peer):
    pub, sub_addr, req_addr, _ = peer
    client = create_app(sub_addr, req_addr).test_client()
    wait_for_state(client, pub, {'message': 'first'})
    r = client.get('/api/stream', buffered=False)
    assert r.mimetype == 'text/event-stream'
    pub.send_json({'message': 'live'})
    line = next(c for c in map(bytes.decode, r.response) if c.startswith('data:'))
    assert json.loads(line[5:])['message'] in ('first', 'live')
    r.close()


def test_stream_keeps_alive_with_no_state():
    client = create_app('tcp://127.0.0.1:1', 'tcp://127.0.0.1:1').test_client()
    r = client.get('/api/stream', buffered=False)
    assert next(iter(r.response)).decode() == ': keep-alive\n\n'
    r.close()


def test_video_relays_a_published_frame():
    from camera.client import Frame
    from camera.service import CameraPublisher
    cam = CameraPublisher(port=0)
    client = create_app('tcp://127.0.0.1:1', 'tcp://127.0.0.1:1', camera_addr=cam.addr).test_client()
    frame = Frame(seq=0, t=1.0, width=640, height=480, jpeg=b'\xff\xd8fakejpeg\xff\xd9')
    stop = threading.Event()

    def live_camera():
        while not stop.is_set():
            cam.publish(frame)
            time.sleep(0.03)
    threading.Thread(target=live_camera, daemon=True).start()
    try:
        deadline = time.monotonic() + 3
        while not client.get('/api/camera').get_json()['frames']:
            assert time.monotonic() < deadline, "camera frames never arrived"
            time.sleep(0.05)
        status = client.get('/api/camera').get_json()
        assert (status['width'], status['height']) == (640, 480) and status['fps'] > 0
        r = client.get('/video', buffered=False)
        assert r.mimetype == 'multipart/x-mixed-replace'
        first = next(iter(r.response))
        assert b'Content-Type: image/jpeg' in first and b'\xff\xd8fakejpeg\xff\xd9' in first
        r.close()
    finally:
        stop.set()


def test_camera_status_without_camera():
    client = create_app('tcp://127.0.0.1:1', 'tcp://127.0.0.1:1', camera_addr='tcp://127.0.0.1:1').test_client()
    r = client.get('/api/camera')
    assert r.status_code == 200 and r.get_json()['frames'] is False


def test_task_is_forwarded(peer):
    _, sub_addr, req_addr, received = peer
    client = create_app(sub_addr, req_addr).test_client()
    r = client.post('/api/task', json={'task': 'pick up the cup'})
    assert r.status_code == 200 and r.get_json() == {'ok': True}
    assert received == [{'cmd': 'set_task', 'task': 'pick up the cup'}]


def test_session_commands_are_forwarded(peer):
    _, sub_addr, req_addr, received = peer
    client = create_app(sub_addr, req_addr).test_client()
    for cmd in ('start', 'done', 'keep', 'discard', 'fumble'):
        assert client.post(f'/api/session/{cmd}').status_code == 200
    assert client.post('/api/session/explode').status_code == 404
    assert client.post('/api/session/held').status_code == 404  # the recorder's, not the page's
    assert received == [{'cmd': 'session', 'command': c} for c in ('start', 'done', 'keep', 'discard', 'fumble')]


def test_stream_is_throttled_to_25hz(peer):
    pub, sub_addr, req_addr, _ = peer
    client = create_app(sub_addr, req_addr).test_client()
    wait_for_state(client, pub, {'n': -1})
    stop = threading.Event()

    def flood():
        n = 0
        while not stop.is_set():
            pub.send_json({'n': n})
            n += 1
            time.sleep(0.01)

    t = threading.Thread(target=flood, daemon=True)
    t.start()
    r = client.get('/api/stream', buffered=False)
    events, start = 0, time.monotonic()
    for chunk in r.response:
        if chunk.decode().startswith('data:'):
            events += 1
        if time.monotonic() - start > 1.0:
            break
    stop.set()
    t.join()
    r.close()
    assert 10 <= events <= 30


def test_video_is_capped_at_10_fps():
    from camera.client import Frame
    from camera.service import CameraPublisher
    cam = CameraPublisher(port=0)
    client = create_app('tcp://127.0.0.1:1', 'tcp://127.0.0.1:1', camera_addr=cam.addr).test_client()
    stop = threading.Event()

    def live_camera():  # 50 fps
        seq = 0
        while not stop.is_set():
            cam.publish(Frame(seq=seq, t=seq / 50, width=640, height=360, jpeg=b'\xff\xd8%d\xff\xd9' % seq))
            seq += 1
            time.sleep(0.02)
    threading.Thread(target=live_camera, daemon=True).start()
    try:
        deadline = time.monotonic() + 3
        while not client.get('/api/camera').get_json()['frames']:
            assert time.monotonic() < deadline, "camera frames never arrived"
            time.sleep(0.05)
        r = client.get('/video', buffered=False)
        parts = iter(r.response)
        next(parts)
        start = time.monotonic()
        n = 0
        while time.monotonic() - start < 1.0:
            next(parts)
            n += 1
        r.close()
        assert 7 <= n <= 11, n
    finally:
        stop.set()

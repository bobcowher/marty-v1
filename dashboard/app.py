"""Marty's dashboard: a web page for calibrating joints and watching live state.

Runs as its own service (marty-dashboard), separate from main.py, so a fault
here can't stall the arm. It subscribes to main.py's state (ZMQ 5557) and
forwards commands to it (ZMQ 5558). Open http://marty.local:8080.

    python -m dashboard.app
"""
import collections
import json
import threading
import time

import zmq
from flask import Flask, Response, abort, jsonify, request

from camera.client import PORT as CAMERA_PORT, decode
from dashboard.bluetooth import Bluetooth

HOME_GRIPPER_TIMEOUT_MS = 30000  # gripper homing blocks main.py for seconds
KEEPALIVE_S = 1.0  # stream comment when no state arrives, so a closed tab is noticed
VIDEO_IDLE_S = 5.0  # end a /video response after this long without frames (the page retries)
STREAM_MIN_GAP_S = 0.04  # main.py publishes at 50 Hz; the page needs at most 25
VIDEO_MIN_GAP_S = 0.1  # 10 fps is plenty to watch by, and Wi-Fi is marty's bottleneck (2026-12-06)
PAGE_SESSION_COMMANDS = ('start', 'done', 'keep', 'discard', 'fumble')  # 'held' is the recorder's


def create_app(sub_addr="tcp://localhost:5557", req_addr="tcp://localhost:5558", req_timeout_ms=1000,
               home_timeout_ms=HOME_GRIPPER_TIMEOUT_MS, camera_addr=f"tcp://localhost:{CAMERA_PORT}",
               bluetooth=None):
    app = Flask(__name__, static_folder='static', static_url_path='/static')
    bt = bluetooth or Bluetooth()
    ctx = zmq.Context.instance()
    latest = {'state': None, 'at': 0.0, 'seq': 0}
    arrived = threading.Condition()  # wakes /api/stream when a state comes in

    def subscribe():
        sub = ctx.socket(zmq.SUB)
        sub.setsockopt_string(zmq.SUBSCRIBE, '')
        sub.connect(sub_addr)
        while True:
            state = sub.recv_json()
            with arrived:
                latest['state'] = state
                latest['at'] = time.monotonic()
                latest['seq'] += 1
                arrived.notify_all()

    threading.Thread(target=subscribe, daemon=True).start()

    # Camera: the dashboard is just another consumer of the camera service
    camera = {'frame': None, 'at': 0.0, 'arrivals': collections.deque(maxlen=30)}
    camera_arrived = threading.Condition()

    def watch_camera():
        sub = ctx.socket(zmq.SUB)
        sub.setsockopt(zmq.SUBSCRIBE, b'')
        sub.setsockopt(zmq.RCVHWM, 2)
        sub.connect(camera_addr)
        while True:
            frame = decode(sub.recv_multipart())
            with camera_arrived:
                camera['frame'] = frame
                camera['at'] = time.monotonic()
                camera['arrivals'].append(camera['at'])
                camera_arrived.notify_all()

    threading.Thread(target=watch_camera, daemon=True).start()

    req_lock = threading.Lock()
    req = {'socket': None}

    def send(cmd, timeout_ms=req_timeout_ms):
        # One command at a time; a second one (e.g. calibrate during gripper
        # homing) is refused rather than queued to run later
        if not req_lock.acquire(blocking=False):
            return jsonify({'ok': False, 'error': 'busy: another command is running'}), 409
        try:
            if req['socket'] is None:
                s = ctx.socket(zmq.REQ)
                s.setsockopt(zmq.LINGER, 0)
                s.connect(req_addr)
                req['socket'] = s
            s = req['socket']
            s.send_json(cmd)
            if s.poll(timeout_ms):
                reply = s.recv_json()
                return jsonify(reply), 200
            # A REQ socket that missed its reply can't send again: start over
            s.close(0)
            req['socket'] = None
            return jsonify({'ok': False, 'error': 'main.py not responding'}), 504
        finally:
            req_lock.release()

    @app.get('/')
    def index():
        return app.send_static_file('index.html')

    @app.get('/api/state')
    def get_state():
        if latest['state'] is None:
            return jsonify({'error': 'no state from main.py'}), 503
        return jsonify({**latest['state'], 'age_s': round(time.monotonic() - latest['at'], 1)})

    @app.get('/api/stream')
    def stream():
        """Server-sent events: main.py's state as it arrives, at most 25 Hz."""
        def events():
            seen = 0
            sent_at = 0.0
            while True:
                with arrived:
                    if latest['seq'] == seen:
                        arrived.wait(KEEPALIVE_S)
                    state, seen_now = latest['state'], latest['seq']
                if seen_now == seen or state is None:
                    yield ': keep-alive\n\n'
                    continue
                wait = sent_at + STREAM_MIN_GAP_S - time.monotonic()
                if wait > 0:
                    time.sleep(wait)  # then send the newest, skipping the ones in between
                    with arrived:
                        state, seen_now = latest['state'], latest['seq']
                seen, sent_at = seen_now, time.monotonic()
                yield f"data: {json.dumps(state)}\n\n"
        return Response(events(), mimetype='text/event-stream',
                        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    @app.post('/api/calibrate/<int:joint>')
    def calibrate(joint):
        return send({'cmd': 'calibrate', 'joint': joint})

    @app.post('/api/home_gripper')
    def home_gripper():
        return send({'cmd': 'home_gripper'}, timeout_ms=max(req_timeout_ms, home_timeout_ms))

    @app.post('/api/task')
    def set_task():
        body = request.get_json(silent=True) or {}
        return send({'cmd': 'set_task', 'task': str(body.get('task', ''))})

    @app.post('/api/session/<command>')
    def session_command(command):
        if command not in PAGE_SESSION_COMMANDS:
            abort(404)
        return send({'cmd': 'session', 'command': command})

    @app.post('/api/cancel')
    def cancel():
        return send({'cmd': 'cancel'})

    @app.post('/api/bt/scan')
    def bt_scan():
        bt.start_scan()
        return jsonify({'ok': True})

    @app.get('/api/bt/devices')
    def bt_devices():
        return jsonify({'scanning': bt.scanning, 'devices': bt.devices()})

    def bt_steps(method, mac):
        try:
            steps = method(mac)
        except ValueError as e:
            return jsonify({'ok': False, 'error': str(e)}), 400
        return jsonify({'ok': all(s['ok'] for s in steps), 'steps': steps})

    @app.post('/api/bt/pair/<mac>')
    def bt_pair(mac):
        return bt_steps(bt.pair, mac)

    @app.post('/api/bt/connect/<mac>')
    def bt_connect(mac):
        return bt_steps(bt.connect, mac)

    @app.post('/api/bt/forget/<mac>')
    def bt_forget(mac):
        return bt_steps(bt.forget, mac)

    @app.get('/api/camera')
    def camera_status():
        frame, arrivals = camera['frame'], list(camera['arrivals'])
        age = time.monotonic() - camera['at'] if frame else None
        fps = (len(arrivals) - 1) / (arrivals[-1] - arrivals[0]) if len(arrivals) > 1 and arrivals[-1] > arrivals[0] else 0.0
        return jsonify({'frames': frame is not None and age < 2, 'fps': round(fps, 1),
                        'width': frame.width if frame else None, 'height': frame.height if frame else None,
                        'age_s': None if age is None else round(age, 1)})

    @app.get('/video')
    def video():
        """MJPEG for the page's <img>: the newest frame each time, so a slow browser skips frames."""
        def parts():
            seen = camera['frame']  # compare objects, not seq: seq restarts with the service
            idle_since = sent_at = time.monotonic() - VIDEO_MIN_GAP_S
            while time.monotonic() - idle_since < VIDEO_IDLE_S:
                with camera_arrived:
                    camera_arrived.wait(KEEPALIVE_S)
                    frame = camera['frame']
                if frame is None or frame is seen:
                    continue
                seen = frame
                idle_since = now = time.monotonic()
                if now - sent_at < VIDEO_MIN_GAP_S:
                    continue  # too soon after the last one: skip it
                sent_at = now
                yield (b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: '
                       + str(len(frame.jpeg)).encode() + b'\r\n\r\n' + frame.jpeg + b'\r\n')
        return Response(parts(), mimetype='multipart/x-mixed-replace; boundary=frame',
                        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    return app


if __name__ == "__main__":
    create_app().run(host='0.0.0.0', port=8080, threaded=True)

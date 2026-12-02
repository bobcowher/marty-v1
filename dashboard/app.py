"""Marty's dashboard: a web page for calibrating joints and watching live state.

Runs as its own service (marty-dashboard), separate from main.py, so a fault
here can't stall the arm. It subscribes to main.py's state (ZMQ 5557) and
forwards commands to it (ZMQ 5558). Open http://marty.local:8080.

    python -m dashboard.app
"""
import json
import threading
import time

import zmq
from flask import Flask, Response, jsonify

HOME_GRIPPER_TIMEOUT_MS = 30000  # gripper homing blocks main.py for seconds
KEEPALIVE_S = 1.0  # stream comment when no state arrives, so a closed tab is noticed


def create_app(sub_addr="tcp://localhost:5557", req_addr="tcp://localhost:5558", req_timeout_ms=1000,
               home_timeout_ms=HOME_GRIPPER_TIMEOUT_MS):
    app = Flask(__name__, static_folder='static', static_url_path='/static')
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
        """Server-sent events: each state from main.py as it arrives (25 Hz)."""
        def events():
            seen = 0
            while True:
                with arrived:
                    if latest['seq'] == seen:
                        arrived.wait(KEEPALIVE_S)
                    state, seen_now = latest['state'], latest['seq']
                if seen_now == seen or state is None:
                    yield ': keep-alive\n\n'
                else:
                    seen = seen_now
                    yield f"data: {json.dumps(state)}\n\n"
        return Response(events(), mimetype='text/event-stream',
                        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    @app.post('/api/calibrate/<int:joint>')
    def calibrate(joint):
        return send({'cmd': 'calibrate', 'joint': joint})

    @app.post('/api/home_gripper')
    def home_gripper():
        return send({'cmd': 'home_gripper'}, timeout_ms=max(req_timeout_ms, home_timeout_ms))

    @app.post('/api/cancel')
    def cancel():
        return send({'cmd': 'cancel'})

    # Room for a camera later, e.g. GET /video as MJPEG

    return app


if __name__ == "__main__":
    create_app().run(host='0.0.0.0', port=8080, threaded=True)

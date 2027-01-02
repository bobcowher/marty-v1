"""The station's web app: the HUD page and its API, served where demos are collected.

Everything about marty comes through one marty_client.Marty (shared with the station's
control loop and recorder), so the camera crosses Wi-Fi once and the browser's video is
local. Open http://localhost:8090 on the station machine.
"""
import json
import threading
import time

from flask import Flask, Response, abort, jsonify, request

from marty_gym.protocol import MAX_BASE_OFFSET_DEG, checked_mac as checked

HOME_GRIPPER_TIMEOUT_S = 30   # gripper homing blocks main.py for seconds
COMMAND_TIMEOUT_S = 1.0
KEEPALIVE_S = 1.0             # stream comment when no state arrives, so a closed tab is noticed
VIDEO_IDLE_S = 5.0            # end a /video response after this long without frames (the page retries)
STREAM_MIN_GAP_S = 0.04       # main.py publishes at 50 Hz; the page needs at most 25
BT_JOB_TIMEOUT_S = 75         # pair runs three bluetoothctl steps of up to 20 s each
BT_POLL_S = 0.25
NO_PAD = {'connected': False, 'name': None}
PAGE_SESSION_COMMANDS = ('start', 'done', 'keep', 'discard', 'fumble')  # 'held' is the recorder's
NOT_RESPONDING = 'main.py not responding'
FRAME_WAIT_S = 2.0           # /api/frame?after=: how long to wait for a newer picture


def jpeg_part(jpeg):
    """One frame of a multipart/x-mixed-replace video."""
    return (b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' + str(len(jpeg)).encode()
            + b'\r\n\r\n' + jpeg + b'\r\n')


def create_app(marty, pad_info=lambda: None, home_timeout_s=HOME_GRIPPER_TIMEOUT_S, video_min_gap_s=0.0,
               stats=lambda: {'total': {'demos': 0, 'today': 0, 'seconds': 0.0}, 'tasks': []},
               rename=None, get_phrases=None, set_phrases=None, vla=None, set_mode=None, home=None,
               pad_update=None, go_pose=None, pose_progress=None, links=None, runs=None):
    """marty: a marty_client.Marty. pad_info(): the station pad as the page shows it, or None.
    stats(): the dataset summary (marty_v1_data.Dataset.summary of the recording root).
    rename(task, description): relabel a task folder's demos (Dataset.rename_task);
    raises ValueError for bad input, FileExistsError / RuntimeError when it can't now.
    get_phrases(task) -> {'train', 'eval'} and set_phrases(task, train, eval): a task's phrases
    (Dataset.phrases, whose train list starts with the stored description; Dataset.set_phrases);
    both raise ValueError for a bad task or phrase list.
    video_min_gap_s caps /video (0 = every frame; worth 0.1 when the station runs on marty).
    vla(msg): one request to the VLA server on lab, its reply (vla_server.cli.request).
    set_mode('record' | 'run'): the recorder's mode; raises RuntimeError mid-demo.
    home(): send the arm home, as the pad's Back does; raises RuntimeError mid-demo.
    go_pose(name, base_offset): send the arm to a saved pose, its base turned base_offset degrees;
    an id for pose_progress(id) -> {'status', 'reason'}; raises RuntimeError mid-demo.
    links: the linked tasks (station.links.TaskLinks).
    runs: the policy runs' recordings (station.runs.RunStore).
    pad_update(msg, host): one update from the page's pad (station.browser_pad.BrowserPad.update)."""
    app = Flask(__name__, static_folder='static', static_url_path='/static')
    req_lock = threading.Lock()

    def for_page(state):
        """main.py's state with the station's pad in 'pad' and the robot's in 'robot_pad'."""
        return {**state, 'robot_pad': state.get('pad'), 'pad': pad_info() or NO_PAD}

    def send(cmd, timeout_s=COMMAND_TIMEOUT_S):
        # One command at a time; a second one (e.g. calibrate during gripper homing) is
        # refused rather than queued to run later
        if not req_lock.acquire(blocking=False):
            return jsonify({'ok': False, 'error': 'busy: another command is running'}), 409
        try:
            reply = marty.command(cmd, timeout_s)
        finally:
            req_lock.release()
        return jsonify(reply), (504 if reply.get('error') == NOT_RESPONDING else 200)

    @app.get('/')
    def index():
        return app.send_static_file('index.html')

    @app.get('/docs')
    def docs():
        return app.send_static_file('docs.html')

    @app.get('/api/state')
    def get_state():
        state, _ = marty.wait_state(0, 0)
        if state is None:
            return jsonify({'error': 'no state from main.py'}), 503
        return jsonify({**for_page(state), 'age_s': round(marty.state_age_s(), 1)})

    @app.get('/api/stats')
    def get_stats():
        """The dataset summary, plus 'current': the folder the typed task records into, and
        'linked': the task linked to it (each task in the list has its own 'linked')."""
        from marty_v1_data import Dataset
        task = request.args.get('task', '').strip()
        summary = stats()
        try:
            partner = {t: links.partner(t) if links else None
                       for t in {task, *(k['description'] for k in summary['tasks'])}}
            links_error = None
        except ValueError as e:  # an unreadable links file mustn't hide the demos
            partner, links_error = {}, str(e)
        return jsonify({**summary, 'current': Dataset.task_slug(task) if task else None,
                        'tasks': [{**k, 'linked': partner.get(k['description'])} for k in summary['tasks']],
                        'linked': partner.get(task), 'links_error': links_error})

    @app.post('/api/link')
    def link_task():
        """{'task', 'partner'}: link two tasks by description; partner null unlinks."""
        body = request.get_json(silent=True) or {}
        task, partner = body.get('task'), body.get('partner')
        if links is None or not isinstance(task, str) or 'partner' not in body \
                or not (partner is None or isinstance(partner, str)):
            return jsonify({'ok': False, 'error': 'task and partner are required'}), 400
        try:
            links.unlink(task) if partner is None else links.link(task, partner)
        except ValueError as e:
            return jsonify({'ok': False, 'error': str(e)}), 400
        return jsonify({'ok': True})

    @app.post('/api/rename_task')
    def rename_task():
        body = request.get_json(silent=True) or {}
        task, description = body.get('task'), body.get('description')
        if rename is None or not isinstance(task, str) or not isinstance(description, str):
            return jsonify({'ok': False, 'error': 'task and description are required'}), 400
        try:
            result = rename(task, description)
        except ValueError as e:
            return jsonify({'ok': False, 'error': str(e)}), 400
        except (FileExistsError, RuntimeError) as e:
            return jsonify({'ok': False, 'error': str(e)}), 409
        return jsonify({'ok': True, **result})

    @app.get('/api/phrases/<task>')
    def phrases_get(task):
        if get_phrases is None:
            return jsonify({'ok': False, 'error': 'phrases are not available'}), 400
        try:
            phrases = get_phrases(task)
        except ValueError as e:
            return jsonify({'ok': False, 'error': str(e)}), 400
        return jsonify({'ok': True, 'task': task, 'train': phrases['train'], 'eval': phrases['eval']})

    @app.post('/api/phrases/<task>')
    def phrases_set(task):
        body = request.get_json(silent=True) or {}
        train, eval_ = body.get('train'), body.get('eval')
        lists = all(isinstance(x, list) and all(isinstance(p, str) for p in x) for x in (train, eval_))
        if set_phrases is None or not lists:
            return jsonify({'ok': False, 'error': 'train and eval must be lists of phrases'}), 400
        try:
            set_phrases(task, train, eval_)
        except ValueError as e:
            return jsonify({'ok': False, 'error': str(e)}), 400
        return jsonify({'ok': True})

    @app.get('/api/stream')
    def stream():
        """Server-sent events: main.py's state as it arrives, at most 25 Hz."""
        def events():
            seen, sent_at = 0, 0.0
            while True:
                wait = sent_at + STREAM_MIN_GAP_S - time.monotonic()
                if wait > 0:
                    time.sleep(wait)  # then send the newest, skipping the ones in between
                state, seq = marty.wait_state(seen, KEEPALIVE_S)
                if seq == seen or state is None:
                    yield ': keep-alive\n\n'
                    continue
                seen, sent_at = seq, time.monotonic()
                yield f"data: {json.dumps(for_page(state))}\n\n"
        return Response(events(), mimetype='text/event-stream',
                        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    @app.post('/api/calibrate/<int:joint>')
    def calibrate(joint):
        return send({'cmd': 'calibrate', 'joint': joint})

    @app.get('/api/volume')
    def volume():
        return send({'cmd': 'volume'})

    @app.post('/api/volume')
    def set_volume():
        return send({'cmd': 'volume', 'level': (request.get_json(silent=True) or {}).get('level')})

    @app.post('/api/home_gripper')
    def home_gripper():
        return send({'cmd': 'home_gripper'}, timeout_s=home_timeout_s)

    @app.post('/api/task')
    def set_task():
        body = request.get_json(silent=True) or {}
        return send({'cmd': 'set_task', 'task': str(body.get('task', ''))})

    @app.post('/api/session/<command>')
    def session_command(command):
        if command not in PAGE_SESSION_COMMANDS:
            abort(404)
        return send({'cmd': 'session', 'command': command})

    # The RUN tab: the browser can't speak ZMQ, so its requests to lab pass through here
    def ask_lab(msg):
        return jsonify(vla(msg) if vla else {'ok': False, 'error': 'no lab configured'})

    @app.get('/api/vla/<kind>')
    def vla_get(kind):
        if kind not in ('status', 'checkpoints'):
            abort(404)
        return ask_lab({'kind': kind})

    @app.post('/api/vla/<kind>')
    def vla_post(kind):
        body = request.get_json(silent=True) or {}
        if kind == 'load':
            return ask_lab({'kind': 'load', 'path': str(body.get('path', ''))})
        if kind == 'run':  # source: who asked, kept in lab's run record ('agent' from marty_mcp)
            source = body.get('source') if body.get('source') in ('station', 'agent') else 'station'
            return ask_lab({'kind': 'run', 'text': str(body.get('text', '')), 'source': source})
        if kind == 'settings':  # lab keeps it and checks it against the loaded model
            return ask_lab({'kind': 'settings', 'execute_steps': body.get('execute_steps')})
        if kind == 'stop':
            return ask_lab({'kind': 'stop'})
        abort(404)

    # Recordings of policy runs, which the VLA server writes on this machine
    def with_result(run, lab):
        """A run with no result of its own is going now, has just ended, or the server died in it.
        lab: the VLA server's status."""
        if run['result']:
            return run
        now, last = lab.get('run') or {}, lab.get('last') or {}
        if not lab.get('ok'):
            result = "no result yet (the VLA server isn't answering)"
        elif now.get('recording') == run['name']:
            result = 'in progress'
        elif last.get('recording') == run['name']:
            result = last['result']
        else:
            result = 'interrupted'
        return {**run, 'result': result}

    def lab_status(found):
        """The VLA server's status if any of these runs needs it (see with_result)."""
        return vla({'kind': 'status'}) if vla and not all(r['result'] for r in found) else {}

    def recorded(read):
        """read()'s answer, or 404 when there is no such recording."""
        if runs is None:
            return jsonify({'ok': False, 'error': 'this station has no recordings folder'}), 404
        try:
            return read()
        except KeyError:
            return jsonify({'ok': False, 'error': 'no such recording'}), 404

    @app.get('/api/runs')
    def runs_list():
        def read():
            found = runs.list()
            lab = lab_status(found)
            return jsonify({'ok': True, 'runs': [with_result(r, lab) for r in found]})
        return recorded(read)

    @app.get('/api/runs/<name>')
    def runs_get(name):
        def read():
            run = runs.get(name)
            return jsonify({'ok': True, 'run': with_result(run, lab_status([run]))})
        return recorded(read)

    @app.get('/api/runs/<name>/frame/<int:step>')
    def runs_frame(name, step):
        return recorded(lambda: Response(runs.frame(name, step), mimetype='image/jpeg'))

    @app.get('/runs/<name>/video')
    def runs_video(name):
        """The run in a browser, at the speed it happened; it stops on the last frame."""
        def read():
            runs.get(name)      # a 404 now rather than an empty video
            return Response((jpeg_part(jpeg) for jpeg in runs.play(name)),
                            mimetype='multipart/x-mixed-replace; boundary=frame',
                            headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
        return recorded(read)

    @app.post('/api/pad')
    def pad():
        if pad_update is None:
            return jsonify({'ok': False, 'error': 'no browser pad'}), 404
        return jsonify(pad_update(request.get_json(silent=True) or {}, request.remote_addr))

    @app.post('/api/home')
    def go_home():
        """homes_completed: main.py's count before this one, so a caller can wait for it to go up."""
        state, _ = marty.wait_state(0, 0)
        try:
            if home:
                home()
        except RuntimeError as e:
            return jsonify({'ok': False, 'error': str(e)}), 409
        return jsonify({'ok': True, 'homes_completed': (state or {}).get('homes_completed', 0)})

    # Saved poses and the rules for moving to them live on marty (core/poses.py), which checks
    # them; they come back in its state. GO goes through the recorder, like HOME: a move needs
    # a client that keeps sending hellos.
    @app.post('/api/poses/<action>')
    def poses(action):
        body = request.get_json(silent=True) or {}
        if action == 'save':
            return send({'cmd': 'save_pose', 'name': body.get('name'), 'replace': body.get('replace') is True})
        if action == 'delete':
            return send({'cmd': 'delete_pose', 'name': body.get('name')})
        if action == 'rules':
            return send({'cmd': 'set_rules', 'rules': body.get('rules')})
        if action == 'reset_rules':
            return send({'cmd': 'reset_rules'})
        if action == 'stop':  # ends any pose move, whoever asked for it
            return send({'cmd': 'stop_pose'})
        if action != 'go':
            abort(404)
        offset = body.get('base_offset', 0.0)
        if go_pose is None or not isinstance(body.get('name'), str):
            return jsonify({'ok': False, 'error': 'which pose?'}), 400
        if (not isinstance(offset, (int, float)) or isinstance(offset, bool)
                or not abs(offset) <= MAX_BASE_OFFSET_DEG):
            return jsonify({'ok': False, 'error': f"base_offset is -{MAX_BASE_OFFSET_DEG:.0f} to "
                                                  f"{MAX_BASE_OFFSET_DEG:.0f} degrees"}), 400
        try:
            ask = go_pose(body['name'], float(offset))
        except RuntimeError as e:
            return jsonify({'ok': False, 'error': str(e)}), 409
        return jsonify({'ok': True, 'id': ask})

    @app.get('/api/poses/move/<int:ask>')
    def pose_move(ask):
        """What became of the move /api/poses/go gave this id; 't' is marty's clock as of the answer."""
        if pose_progress is None:
            abort(404)
        progress = pose_progress(ask)
        state, _ = marty.wait_state(0, 0)  # after: a done move's 't' is no earlier than its end
        return jsonify({**progress, 't': (state or {}).get('t')})

    @app.post('/api/mode')
    def mode():
        wanted = (request.get_json(silent=True) or {}).get('mode')
        if wanted not in ('record', 'run'):
            return jsonify({'ok': False, 'error': 'mode is record or run'}), 400
        try:
            if set_mode:
                set_mode(wanted)
        except RuntimeError as e:
            return jsonify({'ok': False, 'error': str(e)}), 409
        return jsonify({'ok': True})

    @app.post('/api/clear_slip')
    def clear_slip():
        return send({'cmd': 'clear_slip'})

    @app.post('/api/cancel')
    def cancel():
        return send({'cmd': 'cancel'})

    # Bluetooth runs on marty (main.py's worker thread). pair/connect/forget start a job
    # there, then this request waits for that job's result, so the page sees the same
    # synchronous reply it always has.
    def bt(action, mac=None, timeout_s=COMMAND_TIMEOUT_S):
        return marty.command({'cmd': 'bt', 'action': action, 'mac': mac}, timeout_s)

    @app.post('/api/bt/scan')
    def bt_scan():
        r = bt('scan')
        return jsonify(r), (504 if r.get('error') == NOT_RESPONDING else 200)

    @app.get('/api/bt/devices')
    def bt_devices():
        r = bt('devices')
        if not r.get('ok'):
            return jsonify(r), 504 if r.get('error') == NOT_RESPONDING else 200
        return jsonify({'scanning': r['scanning'], 'devices': r['devices']})

    def bt_job(action, mac):
        try:
            mac = checked(mac)
        except ValueError as e:
            return jsonify({'ok': False, 'error': str(e)}), 400
        started = bt(action, mac)
        if not started.get('ok'):
            return jsonify(started), 504 if started.get('error') == NOT_RESPONDING else 409
        job = started['job']
        deadline = time.monotonic() + BT_JOB_TIMEOUT_S
        while time.monotonic() < deadline:
            time.sleep(BT_POLL_S)
            last = bt('devices').get('last')
            if last and last.get('job') == job:
                return jsonify({'ok': last['ok'], 'steps': last['steps']})
        return jsonify({'ok': False, 'error': f"no result from marty after {BT_JOB_TIMEOUT_S} s"}), 504

    @app.post('/api/bt/pair/<mac>')
    def bt_pair(mac):
        return bt_job('pair', mac)

    @app.post('/api/bt/connect/<mac>')
    def bt_connect(mac):
        return bt_job('connect', mac)

    @app.post('/api/bt/forget/<mac>')
    def bt_forget(mac):
        return bt_job('forget', mac)

    @app.get('/api/camera')
    def camera_status():
        frame, age = marty.latest_frame(), marty.frame_age_s()
        return jsonify({'frames': frame is not None and age < 2, 'fps': round(marty.frame_rate(), 1),
                        'width': frame.width if frame else None, 'height': frame.height if frame else None,
                        'age_s': None if frame is None else round(age, 1)})

    @app.get('/api/frame')
    def still():
        """The newest picture as one JPEG, for agents. ?after=T waits up to FRAME_WAIT_S for one taken
        at or after T (marty's clock, as state['t']). X-Frame-T: when it was taken; X-Frame-Age-S: how
        long before marty's newest state."""
        after = request.args.get('after', type=float)
        frame = marty.latest_frame()
        deadline = time.monotonic() + FRAME_WAIT_S
        while after is not None and (frame is None or frame.t < after) and time.monotonic() < deadline:
            frame = marty.wait_frame(frame, max(deadline - time.monotonic(), 0.01)) or frame
        if frame is None:
            return jsonify({'ok': False, 'error': 'no pictures from marty'}), 503
        if after is not None and frame.t < after:
            return jsonify({'ok': False, 'error': 'no new picture since the arm stopped'}), 504
        state, _ = marty.wait_state(0, 0)
        age = (state or {}).get('t', frame.t) - frame.t
        return Response(frame.jpeg, mimetype='image/jpeg',
                        headers={'X-Frame-T': f'{frame.t:.3f}', 'X-Frame-Age-S': f'{age:.2f}',
                                 'Cache-Control': 'no-store'})

    @app.get('/video')
    def video():
        """MJPEG for the page's <img>: the newest frame each time, so a slow browser skips frames."""
        def parts():
            seen = None
            idle_since = time.monotonic()
            sent_at = idle_since - video_min_gap_s
            while time.monotonic() - idle_since < VIDEO_IDLE_S:
                frame = marty.wait_frame(seen, KEEPALIVE_S)
                if frame is None:
                    continue
                seen = frame
                idle_since = now = time.monotonic()
                if now - sent_at < video_min_gap_s:
                    continue  # too soon after the last one: skip it
                sent_at = now
                yield jpeg_part(frame.jpeg)
        return Response(parts(), mimetype='multipart/x-mixed-replace; boundary=frame',
                        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    return app

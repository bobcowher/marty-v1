"""The tools. Everything goes through the station's web API (http://lab.local:8090), the same
one its page uses: one port, and the station arbitrates for the agent as it does for the page.

The agent gets no joint control and can't save poses: it goes only to poses saved on the
station, plus a scan's turn of the base. It can start a task on the VLA policy and follow it.
A cancelled move is stopped (/api/poses/stop); a cancelled wait just stops waiting.
"""
import json
import re
import threading
import time
import urllib.error
import urllib.request

import anyio
from mcp.types import ToolAnnotations

try:  # mcp 2.x
    from mcp.server.mcpserver import Image, MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # mcp 1.x, where MCPServer was FastMCP: works in envs that keep mcp<2 for other tools
    from mcp.server.fastmcp import FastMCP as MCPServer, Image
    from mcp.server.fastmcp.exceptions import ToolError

JOINT_NAMES = ['base', 'shoulder', 'elbow', 'wrist tilt', 'wrist rotate']
HTTP_TIMEOUT_S = 5.0   # the station answers at once; /api/frame?after= waits up to 2 s
STALE_S = 2.0          # a state or picture older than this isn't what the bench looks like now
SETTLE_S = 0.5         # after arriving, wait this long so the picture isn't blurred
POLL_S = 0.1
POSE_ANSWER_S = 3.0    # the station sends a GO on its next tick, and marty lists it at once
POSE_TIMEOUT_S = 120.0
HOME_TIMEOUT_S = 90.0
LOAD_TIMEOUT_S = 120.0  # a checkpoint loads in about a second; a cold disk is slower
MAX_WAIT_S = 120.0     # run_status(wait_s) cap: an MCP call shouldn't hang for minutes
RUNNING = ('running', 'homing')
MAX_LISTED = 50        # list_runs: a week of testing can be hundreds
MAX_FRAMES = 12        # view_run: about 30 KB a picture
OLD_PICTURE_MS = 250   # usually under 100; a run ends at 1000
NOT_APPLIED = {'pad': "the robot's own pad was driving", 'homing': 'the arm was homing',
               'pose': 'the arm was going to a saved pose'}   # main.py's action_source
RUN_NAME = re.compile(r'\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d(-\d+)?')

INSTRUCTIONS = """Marty is a robot arm on the user's workbench with a camera on its wrist. Use these tools to \
see what is physically in front of them instead of asking them to describe it. look() moves nothing, so start \
there; look_from() and scan() move the arm, which their hands or a half-built project may be next to, so move \
only when another view would help. Frames are 640x360 with focus fixed at far: say when something is too small \
or blurred to read rather than guessing. run_task() hands the arm to a learned policy for one task; follow it with \
run_status(wait_s=...) and stop_run() if it goes wrong; list_models() and load_model() switch the policy \
between runs. When a run fails, view_run() shows why: pictures from the run, with what the policy asked for and \
what the arm did at each, and which pictures it looked at (it plans several steps from one); look at the whole run first, then narrow start_s and end_s to where it goes wrong. \
list_runs() has the last week's. Full docs: the station's /docs page."""

LOOKS = ToolAnnotations(read_only_hint=True, open_world_hint=False)
MOVES = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)

RUN_ERRORS = {  # lab's refusals, as the agent should hear them
    'no model loaded': "No model is loaded on lab. The user loads one on the station's RUN tab.",
    'loading': "Lab is still loading a model. Try again in a minute.",
    'no marty': "Lab can't see marty. Is marty on, and has it checked in with lab?",
    'busy': "A run is already going. Use run_status() to follow it or stop_run() to end it.",
    'empty command': "Say what the task is.",
    'lab not answering': "The VLA server on lab isn't answering. Is marty-vla running?",
    'no lab configured': "This station has no VLA server configured.",
    'no such checkpoint': "Lab has no such checkpoint. list_models() shows what it has.",
}


class Cancelled(Exception):
    pass


def http_fetch(base):
    """fetch(method, path, body) -> (status, headers, bytes) against the station at base."""
    def fetch(method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers={'Content-Type': 'application/json'} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()
        except (urllib.error.URLError, OSError) as e:
            raise ToolError(f"Can't reach the station at {base}: {getattr(e, 'reason', e)}. "
                            "Is marty-station running on lab?") from None
    return fetch


class Station:
    """One tool call's view of the station. cancelled is set when the call is."""

    def __init__(self, fetch, cancelled):
        self.fetch = fetch
        self.cancelled = cancelled

    def json(self, method, path, body=None):
        status, _, data = self.fetch(method, path, body)
        try:
            reply = json.loads(data or b'{}')
        except ValueError:
            reply = None
        if not isinstance(reply, dict):
            if status == 404:
                raise ToolError(f"The station doesn't know {path.split('?')[0]}: it needs deploying.")
            raise ToolError(f"The station answered {path} with HTTP {status}.")
        return status, reply

    def sleep(self, s):
        if self.cancelled.wait(s):
            raise Cancelled

    def state(self):
        status, state = self.json('GET', '/api/state')
        if status == 503:
            raise ToolError("No state from marty. Is it on, and is the station connected to it?")
        if status != 200:
            raise ToolError(f"The station's state failed (HTTP {status}).")
        if state.get('age_s', 0) > STALE_S:
            raise ToolError("Marty stopped answering.")
        return state

    def picture(self, after=None):
        """(jpeg, how old it is in s): the newest picture, or the first taken at or after `after`."""
        path = '/api/frame' if after is None else f'/api/frame?after={after:.3f}'
        status, headers, data = self.fetch('GET', path)
        if status == 503:
            raise ToolError("No pictures from marty's camera. Is marty-camera running?")
        if status == 504:
            raise ToolError("The camera sent no new picture after the arm stopped.")
        if status == 404:
            raise ToolError("The station doesn't serve pictures yet: it needs deploying.")
        if status != 200:
            raise ToolError(f"The picture failed (HTTP {status}).")
        age = float({k.lower(): v for k, v in headers.items()}.get('x-frame-age-s', 0))
        if age > STALE_S:
            raise ToolError(f"The newest picture is {age:.0f} s old, so it may not show the bench as it is now.")
        return data, age

    def view(self, after=None):
        """[caption, picture]."""
        jpeg, age = self.picture(after)
        return [f"Taken {max(age, 0):.1f} s ago. {where(self.state())}", Image(data=jpeg, format='jpeg')]

    def go(self, name, base_offset=0.0):
        """Go to a pose; marty's time from which pictures are steady. Cancelling stops the arm."""
        if 'poses' not in self.state():
            raise ToolError("Marty's software doesn't know poses yet: it needs deploying.")
        status, reply = self.json('POST', '/api/poses/go', {'name': name, 'base_offset': base_offset})
        if not reply.get('ok'):
            raise ToolError(f"The arm isn't going to {name!r}: {reply.get('error', f'HTTP {status}')}")
        asked = time.monotonic()
        try:
            while True:
                self.sleep(POLL_S)
                _, move = self.json('GET', f"/api/poses/move/{reply['id']}")
                if move['status'] == 'done':
                    return move['t'] + SETTLE_S
                if move['status'] == 'failed':
                    raise ToolError(f"The arm isn't at {name!r}: {move['reason']}")
                waited = time.monotonic() - asked
                if move['status'] == 'waiting' and waited > POSE_ANSWER_S:
                    raise ToolError("Marty didn't answer the pose request.")
                if waited > POSE_TIMEOUT_S:
                    self.stop_pose()
                    raise ToolError(f"The arm didn't reach {name!r} within {POSE_TIMEOUT_S:.0f} s, so it was stopped.")
        except Cancelled:
            self.stop_pose()
            raise

    def stop_pose(self):
        try:
            self.json('POST', '/api/poses/stop')
        except ToolError:
            pass  # the station is gone, and with it the hellos that keep the move going

    def go_home(self):
        before = self.state()
        status, reply = self.json('POST', '/api/home')
        if not reply.get('ok'):
            raise ToolError(f"The arm isn't going home: {reply.get('error', f'HTTP {status}')}")
        count = reply.get('homes_completed', before.get('homes_completed', 0))
        failed = before.get('homes_failed', 0)
        started, deadline = False, time.monotonic() + HOME_TIMEOUT_S
        while time.monotonic() < deadline:
            self.sleep(POLL_S * 2)
            state = self.state()
            if state.get('homes_completed', 0) > count:
                return "The arm is home."
            if state.get('homes_failed', 0) > failed:
                raise ToolError(f"The arm is NOT home. Homing stopped: {state.get('home_error')}.")
            if state.get('homing'):
                started = True
            elif started:
                raise ToolError("Homing stopped before the arm got home: the pad or another client took over.")
        raise ToolError(f"The arm didn't get home within {HOME_TIMEOUT_S:.0f} s.")

    # ---- the VLA policy on lab, through the station ------------------------------------------
    def lab(self, method, kind, body=None):
        status, reply = self.json(method, f'/api/vla/{kind}', body)
        if status != 200:
            raise ToolError(f"The station's /api/vla/{kind} failed (HTTP {status}).")
        return reply

    def run_status(self):
        reply = self.lab('GET', 'status')
        if not reply.get('ok'):
            raise ToolError(RUN_ERRORS.get(reply.get('error'), f"Lab: {reply.get('error')}"))
        return reply


def pick_checkpoint(checkpoints, model):
    """The checkpoint `model` names: its file name (with or without .pth) or full path."""
    want = model.strip()
    found = [c for c in checkpoints if want in (c['path'], c['name'], c['name'].removesuffix('.pth'))]
    if len(found) == 1:
        return found[0]
    if found:
        raise ToolError(f"{model!r} matches {len(found)} checkpoints: give the full path, one of "
                        + ', '.join(c['path'] for c in found))
    raise ToolError(f"Lab has no checkpoint {model!r}. list_models() shows what it has.")


def where(state):
    angles = ', '.join(f"{n} {'unknown' if a is None else f'{a:.0f}'}"
                       for n, a in zip(JOINT_NAMES, state.get('joint_pos') or []))
    return f"Joints in degrees: {angles}."


def describe_run(status, now=time.time):
    """Lab's status as a few sentences for the agent."""
    model = status.get('model') or {}
    lines = [f"Lab is {status['state']}; it sees marty as {status.get('marty', 'unknown')}."]
    if model.get('path'):
        lines.append(f"Model: {model['path'].rsplit('/', 1)[-1]}, {status.get('execute_steps')} steps per plan.")
    elif status['state'] != 'loading':
        lines.append("No model is loaded.")
    run = status.get('run')
    if run:
        lines.append(f"Run {run['id']} ({run['text']!r}) has been going {now() - run['started']:.0f} s"
                     + (" and is homing the arm." if status['state'] == 'homing' else "."))
    last = status.get('last')
    if last:
        lines.append(f"Last run: {last['id']} ({last['text']!r}) ended {last['result']!r} after {last['steps']} steps."
                     + (f" view_run({last['recording']!r}) shows it." if last.get('recording') else
                        " It was not recorded." if 'recording' in last else ""))   # an older server doesn't say
    return ' '.join(lines)


def listed(run):
    """One recorded run as a line."""
    length = 'length unknown' if run.get('seconds') is None else f"{run['seconds']:.1f} s"
    model = (run.get('model') or 'no model').rsplit('/', 1)[-1]
    return f"{run['name']}  {run['task']!r}  {run['result']}, {length}, {model}, from {run.get('source') or 'unknown'}"


def spread(steps, n):
    """n of steps, evenly spaced, with the first and the last."""
    if n >= len(steps):
        return steps
    if n == 1:
        return [steps[len(steps) // 2]]
    return [steps[round(i * (len(steps) - 1) / (n - 1))] for i in range(n)]


def looked(step, per_plan):
    """Whether the policy looked at this step's picture: it does every per_plan steps."""
    return step['step'] % per_plan == 0 and step['asked'] is not None


def choose(steps, n, per_plan):
    """n steps to show, from those the policy looked at (and the run's end) if there are enough."""
    best = [s for s in steps if looked(s, per_plan) or s['asked'] is None]
    return spread(best if len(best) >= n else steps, n)


def describe_step(s, per_plan, times):
    """A picture's caption. times: step -> when, to say when the picture behind a plan was taken."""
    def action(a):
        return '[' + ', '.join('?' if v is None else f'{v:.2f}' for v in a) + ']'
    joints = ', '.join(f"{n} {'unknown' if a is None else f'{a:.0f}'}" for n, a in zip(JOINT_NAMES, s['joints']))
    gripper = 'unknown' if s['gripper'] is None else f"{s['gripper']:.2f} (0 open, 1 closed)"
    lines = [f"{s['t']:.2f} s, step {s['step']}. Joints: {joints}. Gripper {gripper}."]
    if s['frame_age_ms'] > OLD_PICTURE_MS:
        lines.append(f"The picture was {s['frame_age_ms'] / 1000:.1f} s behind the joints.")
    if s['asked'] is None:
        return '\n'.join([*lines, "The run ended here."])
    plan = s['step'] - s['step'] % per_plan
    when = f" ({times[plan]:.2f} s)" if plan in times else ""
    lines.append("The policy looked at this picture." if looked(s, per_plan) else
                 f"The policy didn't look at this one: its action was planned from the picture at step {plan}{when}.")
    applied = (action(s['applied']) if s['applied'] is not None
               else f"none, {NOT_APPLIED.get(s.get('driver'), 'the arm was sent nothing')}")
    return '\n'.join([*lines, f"Asked: {action(s['asked'])}. Applied: {applied}."])


def build(station='http://lab.local:8090', fetch=None):
    """The MCP server. fetch(method, path, body) -> (status, headers, bytes), for tests."""
    station = station.rstrip('/')
    fetch = fetch or http_fetch(station)
    server = MCPServer('marty', instructions=INSTRUCTIONS)
    moving = threading.Lock()  # one move at a time; looks and run checks never wait behind one

    def tool(fn, one_at_a_time=False):
        """fn(station, ...) as a tool body: it runs on a thread, and cancelling the call stops it."""
        def call(cancelled, args):
            st = Station(fetch, cancelled)
            if not one_at_a_time:
                return fn(st, *args)
            with moving:
                return fn(st, *args)

        async def run(*args):
            cancelled = threading.Event()
            try:
                return await anyio.to_thread.run_sync(call, cancelled, args, abandon_on_cancel=True)
            finally:
                cancelled.set()
        return run

    look_ = tool(lambda st: st.view())
    look_from_ = tool(lambda st, pose: st.view(st.go(pose)), one_at_a_time=True)

    def scan_body(st, pose):
        angle = (st.state().get('pose_rules') or {}).get('scan_angle', 0.0)
        seen = []
        for offset in (-angle, 0.0, angle):
            try:
                picture = st.view(st.go(pose, offset))
            except ToolError as e:
                if not seen:
                    raise
                return [*seen, f"The scan stopped before base {offset:+.0f} deg: {e}"]
            seen += [f"Base {offset:+.0f} deg from the pose.", *picture]
        return seen
    scan_ = tool(scan_body, one_at_a_time=True)

    def list_poses_body(st):
        state = st.state()
        if 'poses' not in state:
            raise ToolError("Marty's software doesn't know poses yet: it needs deploying.")
        rules = state['pose_rules']
        lines = [f"{name}: " + ', '.join(f"{n} {a:.0f}" for n, a in zip(JOINT_NAMES, angles))
                 for name, angles in sorted(state['poses'].items())]
        return '\n'.join([*(lines or ["No poses saved yet. The user saves them on the station's CONFIGURATION tab."]),
                          f"Scan angle: {rules['scan_angle']:.0f} deg each side. {where(state)}"])
    list_poses_ = tool(list_poses_body)
    go_home_ = tool(lambda st: st.go_home(), one_at_a_time=True)

    def run_task_body(st, task):
        reply = st.lab('POST', 'run', {'text': task, 'source': 'agent'})
        if not reply.get('ok'):
            raise ToolError(RUN_ERRORS.get(reply.get('error'), f"Lab refused the run: {reply.get('error')}"))
        return (f"Run {reply['id']} started: {task!r}. The policy drives the arm until it finishes or times out, "
                "then the arm goes home. Follow it with run_status(wait_s=...); stop_run() ends it.")
    run_task_ = tool(run_task_body)

    def run_status_body(st, wait_s, picture):
        status = st.run_status()
        deadline = time.monotonic() + min(max(wait_s, 0.0), MAX_WAIT_S)
        while status['state'] in RUNNING and time.monotonic() < deadline:
            st.sleep(0.5)
            status = st.run_status()
        out = [describe_run(status)]
        if picture:
            try:
                out += st.view()
            except ToolError as e:
                out.append(f"No picture: {e}")
        return out
    run_status_ = tool(run_status_body)

    def stop_run_body(st):
        status = st.run_status()
        if status['state'] not in RUNNING:
            return "Nothing is running. " + describe_run(status)
        st.lab('POST', 'stop')
        deadline = time.monotonic() + 10.0
        while status['state'] in RUNNING and time.monotonic() < deadline:
            st.sleep(0.25)
            status = st.run_status()
        return "Stopped. The arm stays where the policy left it. " + describe_run(status)
    stop_run_ = tool(stop_run_body)

    def checkpoints(st):
        reply = st.lab('GET', 'checkpoints')
        if not reply.get('ok'):
            raise ToolError(RUN_ERRORS.get(reply.get('error'), f"Lab: {reply.get('error')}"))
        return reply

    def list_models_body(st):
        reply = checkpoints(st)
        if not reply['checkpoints']:
            return "Lab has no checkpoints."
        lines = [f"{c['name']}{'  <- loaded' if c['path'] == reply['loaded'] else ''}  "
                 f"({time.strftime('%Y-%m-%d %H:%M', time.localtime(c['modified']))}, {c['size'] / 1e6:.0f} MB)"
                 for c in reply['checkpoints']]
        return '\n'.join(["Lab's checkpoints, newest first:", *lines])
    list_models_ = tool(list_models_body)

    def load_model_body(st, model):
        chosen = pick_checkpoint(checkpoints(st)['checkpoints'], model)
        reply = st.lab('POST', 'load', {'path': chosen['path']})
        if not reply.get('ok'):
            raise ToolError(RUN_ERRORS.get(reply.get('error'), f"Lab refused the load: {reply.get('error')}"))
        deadline = time.monotonic() + LOAD_TIMEOUT_S
        status = st.run_status()
        while status['model'].get('loading') and time.monotonic() < deadline:
            st.sleep(0.25)
            status = st.run_status()
        model_now = status['model']
        if model_now.get('loading'):
            raise ToolError(f"{chosen['name']} is still loading after {LOAD_TIMEOUT_S:.0f} s. run_status() shows when it's done.")
        if model_now.get('path') != chosen['path']:
            kept = (model_now.get('path') or 'nothing').rsplit('/', 1)[-1]
            raise ToolError(f"{chosen['name']} didn't load: {model_now.get('error') or 'unknown error'}. Loaded now: {kept}.")
        return (f"Loaded {chosen['name']}. Every run from now on uses it, whoever starts it "
                f"(it predicts {model_now.get('chunk_size')} steps; {status.get('execute_steps')} run per plan).")
    load_model_ = tool(load_model_body)

    def recordings(st):
        status, reply = st.json('GET', '/api/runs')
        if status != 200:
            raise ToolError(f"No recordings: {reply.get('error', f'HTTP {status}')}.")
        return reply['runs']

    def list_runs_body(st, day):
        runs = [r for r in recordings(st) if day is None or r['name'].startswith(day.strip() + '_')]
        if not runs:
            return "No runs recorded" + (f" on {day}." if day else " yet.")
        lines = [listed(r) for r in runs[:MAX_LISTED]]
        if len(runs) > MAX_LISTED:
            lines.append(f"... and {len(runs) - MAX_LISTED} older. Give a day (YYYY-MM-DD) to see them.")
        return '\n'.join(["Recorded runs, newest first (named by lab's local time):", *lines])
    list_runs_ = tool(list_runs_body)

    def view_run_body(st, run, start_s, end_s, frames):
        name, warning = run.strip().replace(' ', '_').replace(':', '-'), []
        if name == 'latest':
            runs = recordings(st)
            if not runs:
                raise ToolError("No runs recorded yet.")
            name = runs[0]['name']
            lab = st.lab('GET', 'status')
            newest = lab.get('run') or lab.get('last') or {}
            if 'recording' in newest and newest['recording'] is None:
                warning = [f"The newest run ({newest['text']!r}) was not recorded: this is an older one."]
        status, reply = st.json('GET', f'/api/runs/{name}') if RUN_NAME.fullmatch(name) else (404, {})
        if status != 200:
            raise ToolError(f"There's no recorded run {run!r}. list_runs() shows what there is.")
        found = reply['run']
        per_plan = found.get('execute_steps') or 1
        about = [*warning, listed(found),
                 f"{per_plan} steps per plan: the policy looks at one picture, then acts on that plan for {per_plan} steps."]
        if found.get('dropped'):
            about.append(f"{found['dropped']} steps are missing: the disk couldn't keep up.")
        about.append(f"Video, for the user to open: {station}/runs/{name}/video")
        steps = found['steps']
        if not steps:
            return [*about, "It has no pictures: it ended before the first one."]
        lo, hi = start_s or 0.0, float('inf') if end_s is None else end_s
        shown = [s for s in steps if lo <= s['t'] <= hi]
        if not shown:
            raise ToolError(f"Nothing between {lo:g} and {hi:g} s: the run is {steps[-1]['t']:.1f} s long.")
        if frames > MAX_FRAMES:
            about.append(f"Showing {MAX_FRAMES} pictures: {MAX_FRAMES} is the most in one call.")
        out = ['\n'.join(about)]
        times = {s['step']: s['t'] for s in steps}
        for s in choose(shown, min(max(frames, 1), MAX_FRAMES), per_plan):
            status, _, jpeg = st.fetch('GET', f"/api/runs/{name}/frame/{s['step']}")
            out.append(describe_step(s, per_plan, times))
            out.append(Image(data=jpeg, format='jpeg') if status == 200 else f"(No picture: HTTP {status})")
        return out
    view_run_ = tool(view_run_body)

    @server.tool(annotations=LOOKS, structured_output=False)
    async def look():
        """See what marty's wrist camera sees right now. Moves nothing."""
        return await look_()

    @server.tool(annotations=MOVES, structured_output=False)
    async def look_from(pose: str):
        """Move the arm to a saved pose (see list_poses), then take a picture. The arm says "Moving" first."""
        return await look_from_(pose)

    @server.tool(annotations=MOVES, structured_output=False)
    async def scan(pose: str):
        """Three pictures from a saved pose: base turned to one side, straight, and to the other. Moves the arm."""
        return await scan_(pose)

    @server.tool(annotations=LOOKS, structured_output=False)
    async def list_poses():
        """The saved poses, their joint angles, and where the arm is now. Moves nothing."""
        return await list_poses_()

    @server.tool(annotations=MOVES, structured_output=False)
    async def go_home():
        """Fold the arm to its home pose. This opens the gripper, dropping anything it holds."""
        return await go_home_()

    @server.tool(annotations=MOVES, structured_output=False)
    async def run_task(task: str):
        """Start the learned policy on lab doing one task, in plain words (e.g. "pick up the red cube").
        Returns at once; the arm moves on its own until the task ends. Follow it with run_status."""
        return await run_task_(task)

    @server.tool(annotations=LOOKS, structured_output=False)
    async def run_status(wait_s: float = 0.0, picture: bool = True):
        """How the current or last run is going, with a picture. wait_s (up to 120) first waits for a
        running task to end, so you needn't poll. Moves nothing."""
        return await run_status_(wait_s, picture)

    @server.tool(annotations=LOOKS, structured_output=False)
    async def list_runs(day: str | None = None):
        """The policy runs recorded in the last week, newest first: when, the task, how each ended, how long it
        took and the model. day (YYYY-MM-DD) shows only that day's. Moves nothing."""
        return await list_runs_(day)

    @server.tool(annotations=LOOKS, structured_output=False)
    async def view_run(run: str = 'latest', start_s: float | None = None, end_s: float | None = None,
                       frames: int = 8):
        """See why a run went the way it did: pictures from it, each with the joints, the gripper, the action
        the policy asked for and the one the arm was sent ([base, shoulder, elbow, tilt, rotate, gripper], -1..1).
        The policy plans several steps from one picture; captions say which ones it looked at.
        run is a name from list_runs. frames (up to 12) are spread over start_s..end_s, or the whole run: start
        wide, then narrow the range to where it goes wrong. Moves nothing."""
        return await view_run_(run, start_s, end_s, frames)

    @server.tool(annotations=LOOKS, structured_output=False)
    async def list_models():
        """The policy checkpoints on lab, newest first, and which one is loaded. Moves nothing."""
        return await list_models_()

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False),
                 structured_output=False)
    async def load_model(model: str):
        """Load a checkpoint on lab (its name from list_models, e.g. "marty-v1-vla-27") and wait until it's
        ready. Refused during a run. Every later run uses it, including ones started on the station. Moves nothing."""
        return await load_model_(model)

    @server.tool(annotations=MOVES, structured_output=False)
    async def stop_run():
        """Stop the running task now. The arm stops where it is and does not go home."""
        return await stop_run_()

    return server

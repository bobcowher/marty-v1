"""The tools. Each call opens its own connection and closes it: an idle server costs marty
nothing, and a call that is cancelled stops sending hellos, which stops the arm within a second.

Claude gets no joint control and can't save poses: it goes only to poses saved on the station,
plus a scan's turn of the base.
"""
import contextlib
import math
import threading

import anyio
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from marty_client import Marty
from marty_gym.env import MartyEnv

JOINT_NAMES = ['base', 'shoulder', 'elbow', 'wrist tilt', 'wrist rotate']
CONNECT_S = 4.0      # the first state and frame after connecting (a .local lookup can take 2 s)
STALE_S = 2.0        # a state or frame older than this isn't what the bench looks like now
SETTLE_S = 0.5       # after arriving, wait this long so the picture isn't blurred

INSTRUCTIONS = """Marty is a robot arm on the user's workbench with a camera on its wrist. Use these tools to \
see what is physically in front of them instead of asking them to describe it. look() moves nothing, so start \
there; look_from() and scan() move the arm, which their hands or a half-built project may be next to, so move \
only when another view would help. Frames are 640x360 with focus fixed at far: say when something is too small \
or blurred to read rather than guessing."""

LOOKS = ToolAnnotations(read_only_hint=True, open_world_hint=False)
MOVES = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)


class Cancelled(Exception):
    pass


class Arm:
    """One tool call's connection. cancelled is set when the call is: the next wait ends."""

    def __init__(self, env, cancelled):
        self.env = env
        self.marty = env.backend
        self.abort = lambda: 'cancelled' if cancelled.is_set() else None

    def state(self):
        try:
            state, _ = self.marty.newest_state(CONNECT_S)
        except TimeoutError:
            raise ToolError("No state from marty. Is it on, and is the station running on lab?") from None
        if self.marty.state_age_s() > STALE_S:
            raise ToolError("Marty stopped answering.")
        return state

    def view(self, not_before=-math.inf):
        """[caption, picture]: the newest frame, taken at or after not_before (marty's clock)."""
        state = self.state()
        frame = self.marty.latest_frame() or self.marty.wait_frame(None, CONNECT_S)
        while frame is not None and frame.t < not_before:
            frame = self.marty.wait_frame(frame, STALE_S)
        if frame is None:
            raise ToolError("No pictures from marty's camera. Is marty-camera running?")
        age = self.state()['t'] - frame.t
        if age > STALE_S:
            raise ToolError(f"The newest picture is {age:.0f} s old, so it may not show the bench as it is now.")
        return [f"Taken {max(age, 0):.1f} s ago. {where(state)}", Image(data=frame.jpeg, format='jpeg')]

    def go(self, name, base_offset=0.0):
        """Go to a pose; the marty time from which frames are steady."""
        self.state()
        try:
            if self.env.go_to_pose(name, base_offset, abort=self.abort):
                raise Cancelled
        except (RuntimeError, TimeoutError) as e:
            raise ToolError(f"The arm isn't at {name!r}: {e}") from None
        return self.state()['t'] + SETTLE_S


def where(state):
    angles = ', '.join(f"{n} {'unknown' if a is None else f'{a:.0f}'}"
                       for n, a in zip(JOINT_NAMES, state['joint_pos']))
    return f"Joints in degrees: {angles}."


def build(robot='lab.local', connect=None):
    """The MCP server. connect() -> a Marty, for tests."""
    connect = connect or (lambda: Marty(robot, role='claude'))
    server = MCPServer('marty', instructions=INSTRUCTIONS)
    one_at_a_time = threading.Lock()

    def tool(annotations):
        """Register fn(arm, ...) as a tool: it runs on a thread with its own connection."""
        def register(fn):
            def call(cancelled, args):
                with one_at_a_time, contextlib.closing(connect()) as marty:
                    return fn(Arm(MartyEnv(marty), cancelled), *args)

            async def run(*args):
                cancelled = threading.Event()
                try:
                    return await anyio.to_thread.run_sync(call, cancelled, args, abandon_on_cancel=True)
                finally:
                    cancelled.set()
            return run
        return register

    look_ = tool(LOOKS)(lambda arm: arm.view())
    look_from_ = tool(MOVES)(lambda arm, pose: arm.view(arm.go(pose)))

    @tool(MOVES)
    def scan_(arm, pose):
        angle = (arm.state().get('pose_rules') or {}).get('scan_angle', 0.0)
        seen = []
        for offset in (-angle, 0.0, angle):
            try:
                picture = arm.view(arm.go(pose, offset))
            except ToolError as e:
                if not seen:
                    raise
                return [*seen, f"The scan stopped before base {offset:+.0f} deg: {e}"]
            seen += [f"Base {offset:+.0f} deg from the pose.", *picture]
        return seen

    @tool(LOOKS)
    def list_poses_(arm):
        state = arm.state()
        if 'poses' not in state:
            raise ToolError("Marty's software doesn't know poses yet: it needs deploying.")
        rules = state['pose_rules']
        lines = [f"{name}: " + ', '.join(f"{n} {a:.0f}" for n, a in zip(JOINT_NAMES, angles))
                 for name, angles in sorted(state['poses'].items())]
        return '\n'.join([*(lines or ["No poses saved yet. The user saves them on the station's CONFIGURATION tab."]),
                          f"Scan angle: {rules['scan_angle']:.0f} deg each side. {where(state)}"])

    @tool(MOVES)
    def go_home_(arm):
        arm.state()
        try:
            if arm.env.go_home(abort=arm.abort):
                raise Cancelled
        except TimeoutError as e:
            raise ToolError(str(e)) from None
        return "The arm is home."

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

    return server

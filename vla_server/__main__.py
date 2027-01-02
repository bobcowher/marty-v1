"""The VLA server: python -m vla_server [--vla-repo PATH] [--checkpoint PATH] [--gpu 3060]

Answers on the inbox at once (status says 'loading'), then loads marty-v1-vla's Agent onto
the named card and the checkpoint it last loaded (--checkpoint only when there is none yet).
The station's RUN tab lists the checkpoint dirs and loads another. marty's check-in tells it where marty is; opening that connection never
moves the arm. See docs/architecture (v2) and docs/superpowers/specs/2026-12-13-vla-server-design.md.
"""
import argparse
import os
import socket
import sys
import threading
import time

from marty_gym.protocol import INBOX_PORT
from vla_server.core import EXECUTE_STEPS, VlaServer, is_checkpoint, read_state
from vla_server.fetch import BEEKEEPER, PROJECT, fetch_loop
from vla_server.gpu import check_gpu, use_gpu
from vla_server.recorder import RunRecorder
from vla_server.wire import bind_inbox, serve


def open_marty(host):
    from marty_gym import make_env
    return make_env('live', host=host, client_name=f'vla@{socket.gethostname()}')  # as play.py


# The chunk size is the checkpoint's own (chunk_size_of); STEPS PER PLAN (a server
# setting, core.EXECUTE_STEPS until changed) is how much of it each run executes.
CHUNK_SIZE = 8
N_ACTIONS = 6


def build_agent(vla_repo, chunk_size=CHUNK_SIZE):
    """marty-v1-vla's Agent with its base model and no checkpoint yet."""
    sys.path.insert(0, os.path.abspath(os.path.expanduser(vla_repo)))
    from agent import Agent  # marty-v1-vla: read-only to us
    return Agent(eval=True, max_buffer_size=1,  # no data loaded, so no 100k-frame buffer
                 chunk_size=chunk_size, execute_steps=min(EXECUTE_STEPS, chunk_size))


def chunk_size_of(checkpoint):
    """The action chunk a checkpoint was trained with: its action head's outputs are
    N_ACTIONS per step (48 for 8 steps, 192 for 32). The file doesn't say it any other way."""
    outputs = checkpoint['trainable']['lm_head.output.bias'].shape[0]
    if outputs % N_ACTIONS:
        raise ValueError(f"action head has {outputs} outputs, not a whole number of {N_ACTIONS}-action steps")
    return outputs // N_ACTIONS


def read_checkpoint(path):
    import torch
    return torch.load(path, map_location='cpu')  # as marty-v1-vla's load_the_model reads it


class AgentSwitcher:
    """The server's apply_checkpoint: loads a checkpoint into server.agent, first building an
    agent of the checkpoint's chunk size when the current one differs. A failed load leaves
    the old agent in place (the server then reloads its previous checkpoint into it)."""

    def __init__(self, server, build, read=read_checkpoint):
        self.server = server
        self.build = build    # build(chunk_size) -> a fresh Agent
        self.read = read      # read(path) -> the checkpoint dict

    def __call__(self, path):
        chunk = chunk_size_of(self.read(path))
        agent = self.server.agent
        if agent is None or agent.chunk_size != chunk:
            print(f"Policy: building a {chunk}-step agent for {os.path.basename(path)}", flush=True)
            agent = self.build(chunk)
        agent.vlm.load_the_model(path)
        self.server.agent = agent


def load_agent(vla_repo, checkpoint):
    """An agent with checkpoint loaded, built at the checkpoint's own chunk size."""
    path = os.path.expanduser(checkpoint)
    agent = build_agent(vla_repo, chunk_size_of(read_checkpoint(path)))
    agent.vlm.load_the_model(path)
    return agent


SWEEP_EVERY_S = 3600.0


def sweep_loop(recorder, sleep=time.sleep):
    """Delete expired recordings now and every hour."""
    while True:
        try:
            recorder.sweep()
        except Exception as e:  # e.g. the folder is unreadable: try again in an hour
            print(f"Couldn't clear old recordings: {e}", flush=True)
        sleep(SWEEP_EVERY_S)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--vla-repo', default='~/pythonprojects/marty-v1-vla')
    p.add_argument('--checkpoint', help='the model on first boot; after that the last one loaded')
    p.add_argument('--checkpoint-dir', action='append',
                   help="listed for the RUN tab (repeatable; default: the vla repo's checkpoints/)")
    p.add_argument('--state-file', default='~/.config/marty-vla/server.json',
                   help='remembers the last checkpoint loaded and the settings')
    p.add_argument('--gpu', default='3060', help='part of the card name, as nvidia-smi shows it')
    p.add_argument('--port', type=int, default=INBOX_PORT)
    p.add_argument('--beekeeper', default=BEEKEEPER,
                   help="where finished training runs' models are fetched from ('' to not fetch)")
    p.add_argument('--keep-runs-days', type=float, default=7.0,
                   help="days each run's recording is kept, in runs/ beside --state-file (0: record none)")
    args = p.parse_args(argv)

    use_gpu(args.gpu)  # before torch is imported anywhere
    dirs = args.checkpoint_dir or [os.path.join(args.vla_repo, 'checkpoints')]
    state_file = os.path.expanduser(args.state_file)
    recorder = RunRecorder(os.path.join(os.path.dirname(state_file), 'runs'), keep_days=args.keep_runs_days)
    threading.Thread(target=sweep_loop, args=(recorder,), daemon=True).start()
    server = VlaServer(open_marty, apply_checkpoint=lambda path: switch(path),
                       checkpoint_dirs=dirs, state_file=state_file, recorder=recorder)
    switch = AgentSwitcher(server, build=lambda chunk: build_agent(args.vla_repo, chunk))
    sock = bind_inbox(args.port)
    stop = threading.Event()
    threading.Thread(target=serve, args=(server, sock, stop), daemon=True).start()
    if args.beekeeper:
        threading.Thread(target=fetch_loop, args=(args.beekeeper, PROJECT, os.path.expanduser(dirs[0])),
                         daemon=True).start()
    print(f"VLA server on port {args.port}: loading the policy", flush=True)

    recorded = read_state(state_file).get('checkpoint')
    first = recorded if is_checkpoint(recorded) else args.checkpoint
    # Built at the first checkpoint's chunk size, so loading it doesn't build a second one
    agent = build_agent(args.vla_repo, chunk_size_of(read_checkpoint(os.path.expanduser(first))) if first else CHUNK_SIZE)
    print(f"Policy on {check_gpu(args.gpu)}", flush=True)
    server.set_agent(agent)
    if first:
        print(f"Checkpoint {first}: {server.handle({'kind': 'load', 'path': first})}", flush=True)
    else:
        print("No checkpoint yet: pick one in the station's RUN tab", flush=True)
    try:
        stop.wait()
    except KeyboardInterrupt:
        stop.set()


if __name__ == '__main__':
    main()

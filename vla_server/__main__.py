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

import zmq

from marty_gym.protocol import INBOX_PORT
from vla_server.core import VlaServer, is_checkpoint, read_choice
from vla_server.gpu import check_gpu, use_gpu
from vla_server.wire import serve


def open_marty(host):
    from marty_gym import make_env
    return make_env('live', host=host, client_name=f'vla@{socket.gethostname()}')  # as play.py


# As scripts/play.py runs the policy: predict 8 steps, run all 8 before looking again.
# Agent's own default runs 4, which dithers between directions on the arm.
CHUNK_SIZE = 8
EXECUTE_STEPS = 8


def build_agent(vla_repo):
    """marty-v1-vla's Agent with its base model and no checkpoint yet."""
    sys.path.insert(0, os.path.abspath(os.path.expanduser(vla_repo)))
    from agent import Agent  # marty-v1-vla: read-only to us
    return Agent(eval=True, max_buffer_size=1,  # no data loaded, so no 100k-frame buffer
                 chunk_size=CHUNK_SIZE, execute_steps=EXECUTE_STEPS)


def load_agent(vla_repo, checkpoint):
    agent = build_agent(vla_repo)
    agent.vlm.load_the_model(os.path.expanduser(checkpoint))
    return agent


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--vla-repo', default='~/pythonprojects/marty-v1-vla')
    p.add_argument('--checkpoint', help='the model on first boot; after that the last one loaded')
    p.add_argument('--checkpoint-dir', action='append',
                   help="listed for the RUN tab (repeatable; default: the vla repo's checkpoints/)")
    p.add_argument('--state-file', default='~/.config/marty-vla/server.json',
                   help='remembers the last checkpoint loaded')
    p.add_argument('--gpu', default='3060', help='part of the card name, as nvidia-smi shows it')
    p.add_argument('--port', type=int, default=INBOX_PORT)
    args = p.parse_args(argv)

    use_gpu(args.gpu)  # before torch is imported anywhere
    dirs = args.checkpoint_dir or [os.path.join(args.vla_repo, 'checkpoints')]
    state_file = os.path.expanduser(args.state_file)
    server = VlaServer(open_marty, apply_checkpoint=lambda path: server.agent.vlm.load_the_model(path),
                       checkpoint_dirs=dirs, state_file=state_file)
    sock = zmq.Context.instance().socket(zmq.REP)
    sock.bind(f'tcp://*:{args.port}')
    stop = threading.Event()
    threading.Thread(target=serve, args=(server, sock, stop), daemon=True).start()
    print(f"VLA server on port {args.port}: loading the policy", flush=True)

    agent = build_agent(args.vla_repo)
    print(f"Policy on {check_gpu(args.gpu)}", flush=True)
    server.set_agent(agent)
    recorded = read_choice(state_file)
    first = recorded if is_checkpoint(recorded) else args.checkpoint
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

"""The VLA server: python -m vla_server --vla-repo PATH --checkpoint PATH [--gpu 3060]

Answers on the inbox at once (status says 'loading'), then loads marty-v1-vla's Agent onto
the named card. marty's check-in tells it where marty is; opening that connection never
moves the arm. See docs/architecture (v2) and docs/superpowers/specs/2026-12-13-vla-server-design.md.
"""
import argparse
import os
import socket
import sys
import threading

import zmq

from marty_gym.protocol import INBOX_PORT
from vla_server.core import VlaServer
from vla_server.gpu import check_gpu, use_gpu
from vla_server.wire import serve


def open_marty(host):
    from marty_gym import make_env
    return make_env('live', host=host, client_name=f'vla@{socket.gethostname()}')  # as play.py


def load_agent(vla_repo, checkpoint):
    sys.path.insert(0, os.path.abspath(os.path.expanduser(vla_repo)))
    from agent import Agent  # marty-v1-vla: read-only to us
    agent = Agent(eval=True, max_buffer_size=1)  # no data loaded, so no 100k-frame buffer
    agent.vlm.load_the_model(os.path.expanduser(checkpoint))
    return agent


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--vla-repo', default='~/pythonprojects/marty-v1-vla')
    p.add_argument('--checkpoint', required=True)
    p.add_argument('--gpu', default='3060', help='part of the card name, as nvidia-smi shows it')
    p.add_argument('--port', type=int, default=INBOX_PORT)
    args = p.parse_args(argv)

    use_gpu(args.gpu)  # before torch is imported anywhere
    server = VlaServer(open_marty)
    sock = zmq.Context.instance().socket(zmq.REP)
    sock.bind(f'tcp://*:{args.port}')
    stop = threading.Event()
    threading.Thread(target=serve, args=(server, sock, stop), daemon=True).start()
    print(f"VLA server on port {args.port}: loading {args.checkpoint}", flush=True)

    agent = load_agent(args.vla_repo, args.checkpoint)
    print(f"Policy on {check_gpu(args.gpu)}: ready", flush=True)
    server.agent = agent
    try:
        stop.wait()
    except KeyboardInterrupt:
        stop.set()


if __name__ == '__main__':
    main()

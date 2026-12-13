"""Talk to the VLA server: python -m vla_server.cli [--lab HOST:PORT] run TEXT | stop | status"""
import argparse
import json

import zmq

from marty_gym.protocol import INBOX_PORT

DEFAULT_LAB = f'lab.local:{INBOX_PORT}'


def request(lab, msg, timeout_s=2.0):
    """One request on a fresh socket; a server that doesn't answer in time is reported, not waited on."""
    sock = zmq.Context.instance().socket(zmq.REQ)
    sock.setsockopt(zmq.LINGER, 0)
    try:
        sock.connect(f'tcp://{lab}')
        sock.send_json(msg)
        if not sock.poll(int(timeout_s * 1000)):
            return {'ok': False, 'error': 'lab not answering'}
        return sock.recv_json()
    finally:
        sock.close()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--lab', default=DEFAULT_LAB)
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('run').add_argument('text', nargs='+')
    sub.add_parser('stop')
    sub.add_parser('status')
    args = p.parse_args(argv)
    msg = {'kind': args.cmd}
    if args.cmd == 'run':
        msg.update(text=' '.join(args.text), source='cli')
    print(json.dumps(request(args.lab, msg), indent=2))


if __name__ == '__main__':
    main()

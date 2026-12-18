"""Talk to the VLA server: python -m vla_server.cli [--lab HOST:PORT] run TEXT | stop | status | checkpoints | load PATH"""
import argparse
import json

from marty_client.marty import zmq_request
from marty_gym.protocol import INBOX_PORT

DEFAULT_LAB = f'lab.local:{INBOX_PORT}'


def request(lab, msg, timeout_s=2.0):
    """One request to lab ("host:port"); a server that doesn't answer in time is reported, not waited on."""
    return zmq_request(f'tcp://{lab}', msg, timeout_s, {'ok': False, 'error': 'lab not answering'})


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--lab', default=DEFAULT_LAB)
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('run').add_argument('text', nargs='+')
    sub.add_parser('stop')
    sub.add_parser('status')
    sub.add_parser('checkpoints')
    sub.add_parser('load').add_argument('path', help="a .pth file on lab")
    args = p.parse_args(argv)
    msg = {'kind': args.cmd}
    if args.cmd == 'run':
        msg.update(text=' '.join(args.text), source='cli')
    elif args.cmd == 'load':
        msg.update(path=args.path)
    print(json.dumps(request(args.lab, msg), indent=2))


if __name__ == '__main__':
    main()

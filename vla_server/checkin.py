"""marty's side of the check-in: tell lab "I'm up, here" every 2 s, forever.

Lab is on most of the time and marty isn't, so lab never polls marty: this is how the VLA
server learns where marty is, and its silence is how lab learns marty is gone. It never
touches main.py and never blocks on lab.

    python -m vla_server.checkin [--lab lab.local:5570] [--host ADDRESS]

By default marty sends its IP address on the route to lab, worked out every round: lab
has no mDNS (it can't resolve marty.local), and a reboot can bring a new DHCP lease.
"""
import argparse
import socket
import time

from vla_server.cli import DEFAULT_LAB, request

EVERY_S = 2.0


def address_toward(lab):
    """This machine's IP on the route to lab ("host:port"). Sends nothing (UDP connect)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((lab.rsplit(':', 1)[0], 9))
        return s.getsockname()[0]
    finally:
        s.close()


def checkin_loop(lab, host, send=request, sleep=time.sleep, every_s=EVERY_S, rounds=None, log=print,
                 address=address_toward):
    """Check in every every_s; log only when lab starts or stops answering.
    host None: send address(lab), worked out each round."""
    reached = None
    n = 0
    while rounds is None or n < rounds:
        try:
            me = host or address(lab)
        except OSError as e:  # lab's name doesn't resolve yet, or no network
            me, reply = None, {'ok': False, 'error': f'no route to lab ({e})'}
        if me is not None:
            reply = send(lab, {'kind': 'checkin', 'host': me}, timeout_s=every_s)
        ok = bool(reply.get('ok'))
        if ok != reached:
            log(f"check-in: lab {lab} reached as {me}" if ok
                else f"check-in: {lab}: {reply.get('error', 'refused')}, retrying every {every_s:g} s")
            reached = ok
        n += 1
        sleep(every_s)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--lab', default=DEFAULT_LAB)
    p.add_argument('--host', default=None,
                   help='how lab should reach this marty (default: its IP on the route to lab)')
    args = p.parse_args(argv)
    checkin_loop(args.lab, args.host, log=lambda line: print(line, flush=True))


if __name__ == '__main__':
    main()

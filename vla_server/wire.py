"""The inbox's REP loop: one JSON request in, one JSON reply out."""
import json

import zmq


def serve(server, sock, stop, poll_ms=100):
    """Answer requests on a bound REP socket until stop is set."""
    while not stop.is_set():
        if not sock.poll(poll_ms):
            continue
        raw = sock.recv()
        try:
            request = json.loads(raw)
            reply = server.handle(request) if isinstance(request, dict) else None
        except ValueError:
            reply = None
        sock.send_json(reply if reply is not None else {'ok': False, 'error': 'bad request'})
    sock.close(linger=0)

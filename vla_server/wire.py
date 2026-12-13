"""The inbox's REP loop: one JSON request in, one JSON reply out."""
import json

import zmq


def serve(server, sock, stop, poll_ms=100):
    """Answer requests on a bound REP socket until stop is set."""
    while not stop.is_set():
        if not sock.poll(poll_ms):
            continue
        reply = {'ok': False, 'error': 'bad request'}
        try:
            request = json.loads(sock.recv())
            if isinstance(request, dict):
                reply = server.handle(request)
        except ValueError:
            pass
        except Exception as e:  # one bad request must not kill the inbox
            reply = {'ok': False, 'error': f'server error: {e}'}
        sock.send_json(reply)
    sock.close(linger=0)

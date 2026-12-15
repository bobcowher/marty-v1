"""The inbox's REP loop: one JSON request in, one JSON reply out."""
import json

import zmq


def bind_inbox(port):
    """The inbox's REP socket, bound on every interface (port 0: a random one on localhost).

    On a zmq context of its own: marty's sockets share zmq.Context.instance(), whose one
    I/O thread resolves marty.local on every reconnect, 5 s a try while marty is off; an
    inbox on that thread stopped answering altogether (lab, 2026-12-14)."""
    sock = zmq.Context().socket(zmq.REP)
    if port == 0:
        sock.bind_to_random_port('tcp://127.0.0.1')
    else:
        sock.bind(f'tcp://*:{port}')
    return sock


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

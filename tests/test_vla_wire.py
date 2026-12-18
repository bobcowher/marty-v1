"""The inbox over real ZMQ sockets on localhost."""
import threading
import time

import zmq

from vla_server.cli import request
from vla_server.core import VlaServer
from vla_server.wire import serve


def start(server):
    ctx = zmq.Context.instance()
    sock = ctx.socket(zmq.REP)
    port = sock.bind_to_random_port('tcp://127.0.0.1')
    stop = threading.Event()
    t = threading.Thread(target=serve, args=(server, sock, stop), daemon=True)
    t.start()
    return port, stop, t


def test_wire_round_trip():
    port, stop, t = start(VlaServer(lambda host: None))
    try:
        reply = request(f'127.0.0.1:{port}', {'kind': 'status'})
        assert reply['ok'] and reply['state'] == 'loading' and reply['marty'] == 'down'
    finally:
        stop.set()
        t.join(2)


def test_malformed_request_gets_bad_request():
    port, stop, t = start(VlaServer(lambda host: None))
    try:
        sock = zmq.Context.instance().socket(zmq.REQ)
        sock.setsockopt(zmq.LINGER, 0)
        sock.connect(f'tcp://127.0.0.1:{port}')
        sock.send(b'not json')
        assert sock.poll(2000) and sock.recv_json() == {'ok': False, 'error': 'bad request'}
        sock.close()
    finally:
        stop.set()
        t.join(2)


def test_request_times_out_cleanly():
    sock = zmq.Context.instance().socket(zmq.REP)
    port = sock.bind_to_random_port('tcp://127.0.0.1')  # bound but never answers
    t0 = time.monotonic()
    assert request(f'127.0.0.1:{port}', {'kind': 'status'}, timeout_s=0.5) == \
        {'ok': False, 'error': 'lab not answering'}
    assert time.monotonic() - t0 < 2
    sock.close(linger=0)


def test_an_exception_in_handle_is_answered_and_the_inbox_lives_on():
    # I1: any exception used to kill the serve thread silently
    class Exploding(VlaServer):
        def handle(self, request):
            if request.get('kind') == 'boom':
                raise RuntimeError('kaboom')
            return super().handle(request)
    port, stop, t = start(Exploding(lambda host: None))
    try:
        reply = request(f'127.0.0.1:{port}', {'kind': 'boom'})
        assert reply == {'ok': False, 'error': 'server error: kaboom'}
        assert request(f'127.0.0.1:{port}', {'kind': 'status'})['ok']
    finally:
        stop.set()
        t.join(2)


def test_the_inbox_has_its_own_zmq_context():
    # marty's sockets use zmq.Context.instance(); its one I/O thread resolves marty.local on
    # every reconnect, 5 s a try while marty is off, and an inbox sharing it stops answering
    # (2026-12-14, lab). The inbox gets a context of its own.
    import zmq
    from vla_server.wire import bind_inbox
    sock = bind_inbox(0)
    try:
        assert sock.context is not zmq.Context.instance()
        assert sock.socket_type == zmq.REP
        assert sock.getsockopt_string(zmq.LAST_ENDPOINT).startswith('tcp://')
    finally:
        sock.close(0)
        sock.context.term()

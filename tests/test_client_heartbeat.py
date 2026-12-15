"""A receive-only socket must notice a peer that vanished without closing (marty's power
cut) and redial; before heartbeats the station sat 'lost' on a dead link for 20 hours."""
import socket
import threading
import time

import zmq

from marty_client import marty as client


class BlackHoleRelay:
    """TCP relay to target. black_hole() makes every open link go silent without closing,
    as a peer that lost power does; links opened after that are relayed normally."""

    def __init__(self, target_port):
        self.target = target_port
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen()
        self.port = self.listener.getsockname()[1]
        self.generation = 0
        self.links = 0
        self.held = []
        threading.Thread(target=self._accept, daemon=True).start()

    def black_hole(self):
        self.generation += 1

    def _accept(self):
        while True:
            a, _ = self.listener.accept()
            b = socket.create_connection(('127.0.0.1', self.target))
            self.links += 1
            self.held += [a, b]
            gen = self.generation
            for src, dst in ((a, b), (b, a)):
                threading.Thread(target=self._pipe, args=(src, dst, gen), daemon=True).start()

    def _pipe(self, src, dst, gen):
        while True:
            data = src.recv(65536)
            if not data:
                return
            if gen == self.generation:
                dst.sendall(data)


def received_within(sub, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if sub.poll(50):
            sub.recv()
            return True
    return False


def test_a_subscriber_redials_a_link_that_went_silent(monkeypatch):
    monkeypatch.setattr(client, 'HEARTBEAT_IVL_MS', 100)
    monkeypatch.setattr(client, 'HEARTBEAT_TIMEOUT_MS', 300)
    ctx = zmq.Context()
    pub = ctx.socket(zmq.PUB)
    pub_port = pub.bind_to_random_port('tcp://127.0.0.1')
    relay = BlackHoleRelay(pub_port)
    sub = client.subscriber(ctx, f'tcp://127.0.0.1:{relay.port}')
    stop = threading.Event()

    def publish():
        while not stop.is_set():
            pub.send(b'state')
            time.sleep(0.01)
    threading.Thread(target=publish, daemon=True).start()
    try:
        assert received_within(sub, 2.0)
        relay.black_hole()
        while sub.poll(100):   # drain what was already in flight
            sub.recv()
        assert received_within(sub, 3.0), 'never redialled the silent link'
        assert relay.links == 2
    finally:
        stop.set()
        sub.close(0); pub.close(0); ctx.term()

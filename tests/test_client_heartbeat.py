"""Every socket to marty must notice a peer that vanished without closing (a power cut, a new
Wi-Fi address) and redial. Without heartbeats the station sat 'lost' on a dead state link for
20 hours, and later showed live joints while its control link still pointed at marty's old address."""
import socket
import threading
import time

import pytest
import zmq

from marty_client import Marty
from marty_client import marty as client
from station.relay import MartyRelay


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


def station_push(port):
    """The station's own control socket."""
    marty = Marty('127.0.0.1', state_port=1, camera_port=1, control_port=port)
    return marty._push, marty.close


def relay_push(port):
    """The one that carries lab programs' actions (the VLA server's)."""
    relay = MartyRelay(None, '127.0.0.1', ports={k: 0 for k in ('state', 'command', 'camera', 'control')},
                       robot_control_port=port)
    return relay._push, relay.close


@pytest.fixture(params=[station_push, relay_push])
def control_link(request, monkeypatch):
    """(push, pull, wire): a control socket, main.py's end of it, and the wire between."""
    monkeypatch.setattr(client, 'HEARTBEAT_IVL_MS', 100)
    monkeypatch.setattr(client, 'HEARTBEAT_TIMEOUT_MS', 300)
    ctx = zmq.Context()
    pull = ctx.socket(zmq.PULL)
    wire = BlackHoleRelay(pull.bind_to_random_port('tcp://127.0.0.1'))
    push, close = request.param(wire.port)
    yield push, pull, wire
    close()
    pull.close(0)
    ctx.term()


def ages_received(push, pull, seconds, enough=None):
    """Send the time every 10 ms, as a client sends actions; how old each was on arrival."""
    ages, end = [], time.monotonic() + seconds
    while time.monotonic() < end and (enough is None or len(ages) < enough):
        try:
            push.send_json(time.monotonic(), zmq.NOBLOCK)
        except zmq.Again:
            pass
        while pull.poll(10):
            ages.append(time.monotonic() - pull.recv_json())
    return ages


def test_control_redials_a_link_that_went_silent(control_link):
    push, pull, wire = control_link
    assert ages_received(push, pull, 2.0, enough=5)
    wire.black_hole()
    ages = ages_received(push, pull, 3.0, enough=20)
    assert ages, 'never redialled the silent link'
    assert wire.links == 2
    # what was sent into the dead link must not reach the arm late
    assert max(ages) < 0.2


def test_control_keeps_a_link_that_is_only_idle(control_link):
    push, pull, wire = control_link
    assert ages_received(push, pull, 2.0, enough=1)
    time.sleep(1.0)   # over three timeouts with nothing to send
    assert ages_received(push, pull, 1.0, enough=1)
    assert wire.links == 1

from types import SimpleNamespace

import gripper


def _reply(params=b''):
    body = bytes([1, len(params) + 2, 0]) + params
    return b'\xff\xff' + body + bytes([~sum(body) & 0xFF])


class FakeServo:
    """Answers STS packets like the XR3230. Records WRITEs as (addr, value)."""

    def __init__(self, position):
        self.position = position
        self.silent = False
        self.writes = []
        self._reply = b''

    def reset_input_buffer(self):
        self._reply = b''

    def write(self, pkt):
        instr, params = pkt[4], pkt[5:-1]
        if instr == 0x03:
            addr, data = params[0], params[1:]
            value = data[0] if len(data) == 1 else data[0] | data[1] << 8
            self.writes.append((addr, value))
            self._reply = _reply()
        elif instr == 0x02 and params[0] == 56:
            self._reply = _reply(bytes([self.position & 0xFF, self.position >> 8]))
        else:
            self._reply = _reply()

    def read(self, n):
        if self.silent:
            return b''
        r, self._reply = self._reply, b''
        return r


def test_packet_checksum():
    assert gripper.packet(1, 0x01) == bytes.fromhex('ff ff 01 02 01 fb')
    assert gripper.packet(1, 0x03, bytes([42, 0xfa, 0x00]))[-1] == (~(1 + 5 + 3 + 42 + 0xfa)) & 0xFF


def test_init_holds_current_position_then_enables_torque():
    fake = FakeServo(position=250)
    gripper.Gripper(fake)
    writes = fake.writes
    assert (48, 300) in writes
    assert (42, 250) in writes
    assert writes[-1] == (40, 1)
    assert writes.index((42, 250)) < writes.index((40, 1))


def test_step_moves_toward_closed_and_back():
    fake = FakeServo(position=250)
    g = gripper.Gripper(fake)
    fake.writes.clear()
    g.step(1)
    g.step(-1)
    assert fake.writes == [(42, 260), (42, 250)]


def test_step_zero_writes_nothing():
    fake = FakeServo(position=250)
    g = gripper.Gripper(fake)
    fake.writes.clear()
    g.step(0)
    assert fake.writes == []


def test_step_clamps_and_stops_writing_at_limit(monkeypatch):
    monkeypatch.setattr(gripper, 'CLOSED_TICKS', 255)
    fake = FakeServo(position=250)
    g = gripper.Gripper(fake)
    fake.writes.clear()
    g.step(1)
    g.step(1)
    assert fake.writes == [(42, 255)]


def test_limits_in_either_order(monkeypatch):
    monkeypatch.setattr(gripper, 'OPEN_TICKS', 1000)
    monkeypatch.setattr(gripper, 'CLOSED_TICKS', 200)
    fake = FakeServo(position=500)
    g = gripper.Gripper(fake)
    fake.writes.clear()
    g.step(1)
    assert fake.writes == [(42, 490)]


def test_silent_servo_keeps_last_position_and_does_not_raise():
    fake = FakeServo(position=250)
    g = gripper.Gripper(fake)
    fake.position = 300
    assert g.position() == 300
    fake.silent = True
    assert g.position() == 300
    g.step(1)  # must not raise


def test_find_gripper_port_skips_the_mega(monkeypatch):
    ports = [SimpleNamespace(device='/dev/ttyUSB0', vid=0x1A86),
             SimpleNamespace(device='/dev/ttyUSB1', vid=0x1A86)]
    monkeypatch.setattr(gripper.list_ports, 'comports', lambda: ports)
    assert gripper.find_gripper_port(exclude='/dev/ttyUSB0') == '/dev/ttyUSB1'
    assert gripper.find_gripper_port(exclude=None) == '/dev/ttyUSB0'


def test_connect_returns_none_without_a_port(monkeypatch):
    monkeypatch.setattr(gripper.list_ports, 'comports', lambda: [])
    assert gripper.Gripper.connect(exclude=None) is None

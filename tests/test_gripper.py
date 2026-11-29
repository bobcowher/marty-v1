import json
from types import SimpleNamespace

import pytest

import gripper


def write_limits(path, open_ticks, closed_ticks):
    with open(path, 'w') as f:
        json.dump({'open': open_ticks, 'closed': closed_ticks}, f)


@pytest.fixture(autouse=True)
def fixed_tuning(monkeypatch, tmp_path):
    """Pin the tunables, so tests check the logic, not today's numbers."""
    monkeypatch.setattr(gripper, 'CLOSE_SIGN', 1)
    path = str(tmp_path / 'gripper.json')
    write_limits(path, 0, 4095)
    monkeypatch.setattr(gripper, 'LIMITS_FILE', path)
    monkeypatch.setattr(gripper, 'TICKS_PER_STEP', 10)
    monkeypatch.setattr(gripper, 'MAX_LEAD_TICKS', 100)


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


def test_step_clamps_and_stops_writing_at_limit():
    write_limits(gripper.LIMITS_FILE, 0, 255)
    fake = FakeServo(position=250)
    g = gripper.Gripper(fake)
    fake.writes.clear()
    g.step(1)
    g.step(1)
    assert fake.writes == [(42, 255)]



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


class UnpluggedServo(FakeServo):
    """The USB board vanished: pyserial raises instead of timing out."""

    def __init__(self, position):
        super().__init__(position)
        self.unplugged = False

    def write(self, pkt):
        if self.unplugged:
            raise gripper.serial.SerialException('device disconnected')
        super().write(pkt)


def test_unplugged_board_keeps_last_position_and_does_not_raise():
    fake = UnpluggedServo(position=250)
    g = gripper.Gripper(fake)
    fake.unplugged = True
    assert g.position() == 250
    g.step(1)  # must not raise


def test_goal_cannot_run_far_past_a_stalled_servo():
    fake = FakeServo(position=250)  # closed on something: position stays put
    g = gripper.Gripper(fake)
    for _ in range(30):
        g.position()
        g.step(1)
    assert g.goal <= 250 + gripper.MAX_LEAD_TICKS
    fake.writes.clear()
    g.step(-1)  # opening responds on the first step, not after unwinding
    assert fake.writes == [(42, 250 + gripper.MAX_LEAD_TICKS - gripper.TICKS_PER_STEP)]


def test_reconnect_reapplies_torque_cap_and_holds_where_it_is():
    fake = FakeServo(position=250)
    g = gripper.Gripper(fake)
    fake.silent = True
    g.position()
    for _ in range(5):
        g.step(1)  # unanswered; must not walk the goal while lost
    fake.silent = False
    fake.position = 400  # servo reset and sagged while we couldn't see it
    fake.writes.clear()
    assert g.position() == 400
    assert (48, 300) in fake.writes
    assert (42, 400) in fake.writes
    assert fake.writes[-1] == (40, 1)
    assert g.goal == 400


def test_step_never_moves_the_goal_against_the_button():
    fake = FakeServo(position=250)
    g = gripper.Gripper(fake)
    fake.position = 600  # pushed toward closed, far past its goal
    g.position()
    fake.writes.clear()
    g.step(-1)  # open: the goal may hold or open further, never close
    assert all(v <= 250 for addr, v in fake.writes if addr == 42)
    assert g.goal <= 250


def test_position_mode_setup_selects_position_mode_with_torque_off():
    fake = FakeServo(position=250)
    gripper.Gripper(fake)
    assert fake.writes.index((40, 0)) < fake.writes.index((33, 0)) < fake.writes.index((40, 1))


def test_without_limits_the_gripper_is_locked(tmp_path):
    fake = FakeServo(position=250)
    g = gripper.Gripper(fake, limits_file=str(tmp_path / 'none.json'))
    assert g.limits is None
    fake.writes.clear()
    g.step(1)
    g.step(-1)
    assert fake.writes == []


def test_limits_round_trip(tmp_path):
    p = str(tmp_path / 'g.json')
    gripper.save_limits(p, 3750, 1050)
    assert gripper.load_limits(p) == (3750, 1050)
    gripper.clear_limits(p)
    gripper.clear_limits(p)
    assert gripper.load_limits(p) is None


def test_unreadable_limits_file_locks(tmp_path):
    p = tmp_path / 'g.json'
    p.write_text('not json')
    assert gripper.load_limits(str(p)) is None

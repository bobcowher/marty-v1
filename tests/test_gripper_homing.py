import pytest

from core import gripper


def _reply(params=b''):
    body = bytes([1, len(params) + 2, 0]) + params
    return b'\xff\xff' + body + bytes([~sum(body) & 0xFF])


def _u16(v):
    return bytes([v & 0xFF, v >> 8 & 0xFF])


class SimServo:
    """An STS servo on a mechanism with hard stops, on a fake clock.

    Unwrapped position moves at the commanded wheel speed and stops dead at
    `stops` (lo, hi), where it reports speed 0. stops=None spins freely.
    Position mode isn't modelled beyond recording the goal.
    """

    def __init__(self, start, stops, silent_after=None):
        self.t = 100.0
        self._last = self.t
        self.u = float(start)
        self.stops = stops
        self.silent_after = silent_after
        self.mode = 0
        self.torque = 0
        self.speed = 0
        self.goal = None
        self.regs = {9: 0, 11: 4095, 55: 1}
        self.writes = []
        self.drop = {}  # (addr, value) -> occurrence numbers (0-based) to lose, or 'all'
        self._seen = {}
        self._reply = b''

    def clock(self):
        return self.t

    def sleep(self, dt):
        self.t += dt

    def _advance(self):
        dt, self._last = self.t - self._last, self.t
        self._pinned = False
        if self.mode == 1 and self.torque:
            u = self.u + self.speed * dt
            if self.stops:
                lo, hi = self.stops
                if u <= lo or u >= hi:
                    self._pinned = True
                u = min(max(u, lo), hi)
            self.u = u

    @property
    def raw(self):
        return int(round(self.u)) % 4096

    def reset_input_buffer(self):
        self._reply = b''

    def write(self, pkt):
        self._advance()
        if self.silent_after is not None and self.t - 100 >= self.silent_after:
            self._reply = b''
            return
        instr, params = pkt[4], pkt[5:-1]
        if instr == 0x03:
            addr, data = params[0], params[1:]
            value = data[0] if len(data) == 1 else data[0] | data[1] << 8
            n = self._seen[(addr, value)] = self._seen.get((addr, value), -1) + 1
            lost = self.drop.get((addr, value), ())
            if lost == 'all' or n in lost:
                self._reply = b''  # servo busy storing: write lost, no reply
                return
            self.writes.append((addr, value))
            if addr == 33:
                self.mode = value
            elif addr == 40:
                self.torque = value
            elif addr == 42:
                self.goal = value
            elif addr == 46:
                self.speed = -(value & 0x7FFF) if value & 0x8000 else value
            elif addr in self.regs:
                self.regs[addr] = value
            self._reply = _reply()
        elif instr == 0x02:
            addr, n = params[0], params[1]
            if addr == 56:
                spd = 0 if (self.mode != 1 or self._pinned) else self.speed
                spd_reg = (abs(spd) | 0x8000) if spd < 0 else spd
                data = _u16(self.raw) + _u16(spd_reg)
            elif addr in (9, 11):
                data = _u16(self.regs[addr])
            else:
                data = bytes([self.regs.get(addr, 0)]) * n
            self._reply = _reply(data[:n])
        else:
            self._reply = _reply()

    def read(self, n):
        r, self._reply = self._reply, b''
        return r


@pytest.fixture(autouse=True)
def real_direction(monkeypatch):
    monkeypatch.setattr(gripper, 'CLOSE_SIGN', -1)  # closing runs toward lower ticks


def homed(tmp_path, start, stops, saved=None, silent_after=None):
    path = str(tmp_path / 'gripper.json')
    if saved:
        gripper.save_limits(path, *saved)
    sim = SimServo(start, stops, silent_after)
    return gripper.Gripper(sim, limits_file=path), sim, path


def test_home_finds_both_stops_and_saves_limits(tmp_path):
    g, sim, path = homed(tmp_path, start=3700, stops=(1000, 3800))
    assert g.home(sim.clock, sim.sleep) is True
    assert g.limits == (3750, 1050)
    assert gripper.load_limits(path) == (3750, 1050)
    assert sim.mode == 0 and sim.goal == 3750


def test_home_writes_servo_angle_limits(tmp_path):
    g, sim, path = homed(tmp_path, start=3700, stops=(1000, 3800))
    g.home(sim.clock, sim.sleep)
    w = sim.writes
    assert w.index((55, 0)) < w.index((9, 1050)) < w.index((55, 1), w.index((9, 1050)))
    assert (11, 3750) in w
    assert sim.regs[9] == 1050 and sim.regs[11] == 3750


def test_homed_gripper_moves_within_the_new_limits(tmp_path):
    g, sim, path = homed(tmp_path, start=3700, stops=(1000, 3800))
    g.home(sim.clock, sim.sleep)
    g.goal = 1060
    g._position = 1060
    sim.writes.clear()
    g.step(1)  # close
    g.step(1)
    assert [v for a, v in sim.writes if a == 42] == [1050]


def test_home_without_a_stop_fails_and_stays_locked_after_restart(tmp_path):
    g, sim, path = homed(tmp_path, start=3700, stops=None, saved=(3750, 1050))
    assert g.limits == (3750, 1050)
    assert g.home(sim.clock, sim.sleep) is False
    assert g.limits is None and gripper.load_limits(path) is None
    assert sim.clock() < 100 + 2 * (4096 / 300 + 2)  # bounded: didn't spin forever
    assert sim.mode == 0  # back in position mode: not spinning (reg 46 is then move speed)
    restarted = gripper.Gripper(sim, limits_file=path)
    assert restarted.limits is None


def test_home_fails_when_stops_straddle_the_seam(tmp_path):
    g, sim, path = homed(tmp_path, start=200, stops=(-300, 2500))
    assert g.home(sim.clock, sim.sleep) is False
    assert g.limits is None


def test_home_fails_on_a_short_stroke(tmp_path):
    g, sim, path = homed(tmp_path, start=3700, stops=(3600, 3750))
    assert g.home(sim.clock, sim.sleep) is False
    assert g.limits is None


def test_home_fails_when_the_servo_goes_silent(tmp_path):
    g, sim, path = homed(tmp_path, start=3700, stops=(1000, 3800), silent_after=1.0)
    assert g.home(sim.clock, sim.sleep) is False
    assert g.limits is None
    assert sim.clock() < 100 + 1.0 + 2  # gave up promptly


def test_home_retries_a_dropped_eeprom_relock(tmp_path):
    g, sim, path = homed(tmp_path, start=3700, stops=(1000, 3800))
    sim.drop[(55, 1)] = {1}  # 0 = re-lock after widening; 1 = after the final limits
    assert g.home(sim.clock, sim.sleep) is True
    assert sim.regs[55] == 1


def test_home_fails_if_eeprom_will_not_relock(tmp_path):
    g, sim, path = homed(tmp_path, start=3700, stops=(1000, 3800))
    sim.drop[(55, 1)] = 'all'
    assert g.home(sim.clock, sim.sleep) is False
    assert g.limits is None

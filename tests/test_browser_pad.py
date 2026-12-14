import pytest

from station.browser_pad import BrowserPad


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def msg(browser='a', axes=(0, 0, 0, 0), buttons=(), pressed=(), dpad=(0, 0), name='Logitech Dual Action'):
    return {'browser': browser, 'name': name, 'axes': list(axes),
            'buttons': {b: True for b in buttons}, 'pressed': list(pressed), 'dpad': list(dpad)}


@pytest.fixture
def pad():
    clock = Clock()
    return BrowserPad(clock=clock), clock


def test_no_updates_read_as_disconnected(pad):
    p, _ = pad
    assert p.read().connected is False


def test_update_reads_back_as_state(pad):
    p, _ = pad
    p.update(msg(), '10.0.0.5')                       # centered first: controls live
    p.update(msg(axes=(0.5, -0.5, 0, 0), buttons=['A']), '10.0.0.5')
    s = p.read()
    assert s.connected and s.ready
    assert s.left_x == pytest.approx((0.5 - 0.15) / 0.85)
    assert s.left_y == pytest.approx((0.5 - 0.15) / 0.85)   # browser y is down-positive; State is up
    assert s.buttons['A'] is True and s.buttons['B'] is False


def test_stale_updates_read_as_disconnected(pad):
    p, clock = pad
    p.update(msg(), 'h')
    clock.t += 0.31
    assert p.read().connected is False


def test_presses_between_sends_count_once(pad):
    p, _ = pad
    p.update(msg(pressed=['Start']), 'h')
    assert p.pressed('Start') is True
    assert p.pressed('Start') is False


def test_clear_presses_forgets_them(pad):
    p, _ = pad
    p.update(msg(pressed=['Back']), 'h')
    p.clear_presses()
    assert p.pressed('Back') is False


def test_second_browser_is_refused_while_holder_sends(pad):
    p, clock = pad
    assert p.update(msg('a'), 'h1')['driving'] is True
    reply = p.update(msg('b', axes=(0.9, 0, 0, 0), pressed=['Start']), 'h2')
    assert reply['driving'] is False
    assert p.read().left_x == 0 and p.pressed('Start') is False
    clock.t += 1.01
    assert p.update(msg('b'), 'h2')['driving'] is True
    assert p.holder == 'b' and p.holder_host == 'h2'


def test_holder_disconnect_releases_at_once(pad):
    p, _ = pad
    p.update(msg('a'), 'h1')
    p.update({'browser': 'a', 'connected': False}, 'h1')
    assert p.read().connected is False
    assert p.update(msg('b'), 'h2')['driving'] is True


def test_sticks_wait_for_center_after_taking_the_pad(pad):
    p, _ = pad
    p.update(msg(axes=(0.9, 0, 0, 0)), 'h')
    s = p.read()
    assert s.ready is False and s.left_x == 0
    p.update(msg(), 'h')
    p.update(msg(axes=(0.9, 0, 0, 0)), 'h')
    assert p.read().ready is True and p.read().left_x > 0


def test_buzz_goes_out_in_the_holders_next_reply(pad):
    p, _ = pad
    p.update(msg(), 'h')
    p.buzz(2)
    assert p.update(msg(), 'h')['buzz'] == 2
    assert p.update(msg(), 'h')['buzz'] == 0


def test_name_says_which_machine(pad):
    p, _ = pad
    assert p.name is None
    p.update(msg(), '10.0.0.5')
    assert p.name == 'Logitech Dual Action on 10.0.0.5'


def test_dpad_passes_through(pad):
    p, _ = pad
    p.update(msg(), 'h')
    p.update(msg(dpad=(0, -1)), 'h')
    assert p.read().dpad == (0, -1)


def test_bad_axes_are_refused(pad):
    p, _ = pad
    reply = p.update({'browser': 'a', 'axes': ['x'], 'buttons': {}}, 'h')
    assert reply['ok'] is False and p.read().connected is False


def test_coming_back_after_a_gap_waits_for_center(pad):
    p, clock = pad
    p.update(msg(), 'h')
    p.update(msg(axes=(0.9, 0, 0, 0)), 'h')
    assert p.read().ready
    clock.t += 0.5                          # tab hidden: stale, the arm stopped
    assert p.read().connected is False
    p.update(msg(axes=(0.9, 0, 0, 0)), 'h')  # back, stick still pushed: must not lurch
    assert p.read().ready is False and p.read().left_x == 0


# ---- PadSwitch: the USB pad first, else the browser's -------------------------------------------
from pygame_controllers.state import State  # noqa: E402

from station.browser_pad import PadSwitch  # noqa: E402


class FakeUsb:
    name = 'Logitech Dual Action'
    quit_requested = False

    def __init__(self, connected=True):
        self.state = State(connected=connected, ready=connected)
        self.presses, self.buzzes = set(), []

    def read(self):
        return self.state

    def pressed(self, name):
        if name in self.presses:
            self.presses.discard(name)
            return True
        return False

    def clear_presses(self):
        self.presses.clear()

    def buzz(self, pulses=1, **_):
        self.buzzes.append(pulses)


def switch(usb_connected=True):
    clock = Clock()
    usb, browser = FakeUsb(usb_connected), BrowserPad(clock=clock)
    return PadSwitch(usb, browser), usb, browser


def test_usb_pad_wins_while_connected():
    sw, usb, _ = switch()
    sw.read()
    assert sw.update(msg(axes=(0.9, 0, 0, 0)), 'h')['driving'] is False
    assert sw.read() is usb.state
    assert sw.where() == {'where': 'station'}
    sw.buzz(2)
    assert usb.buzzes == [2]


def test_browser_pad_when_usb_unplugged():
    sw, _, _ = switch(usb_connected=False)
    sw.read()
    assert sw.update(msg('a'), '10.0.0.5')['driving'] is True
    assert sw.read().connected
    assert sw.where() == {'where': 'browser', 'browser': 'a', 'host': '10.0.0.5'}
    assert sw.name == 'Logitech Dual Action on 10.0.0.5'


def test_usb_pad_takes_over_and_drops_browser_presses():
    sw, usb, _ = switch(usb_connected=False)
    sw.read()
    sw.update(msg(pressed=['Start']), 'h')
    usb.state = State(connected=True, ready=True)   # plugged in
    sw.read()
    assert sw.pressed('Start') is False


def test_no_usb_pad_at_all():
    sw = PadSwitch(None, BrowserPad(clock=Clock()))
    assert sw.read().connected is False and sw.where() == {'where': None}
    assert sw.update(msg(pressed=['Back']), 'h')['driving'] is True
    assert sw.read().connected and sw.pressed('Back') is True
    assert sw.quit_requested is False

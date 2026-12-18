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


# ---- where: what the page shows next to STATION PAD --------------------------------------------

def test_where_names_the_browser_driving():
    pad = BrowserPad(clock=Clock())
    assert pad.where() == {'where': None}
    pad.update(msg(browser='a'), '10.0.0.5')
    assert pad.where() == {'where': 'browser', 'browser': 'a', 'host': '10.0.0.5'}
    pad.update({'browser': 'a', 'connected': False}, '10.0.0.5')
    assert pad.where() == {'where': None}

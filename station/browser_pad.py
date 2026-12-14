"""The station pad fed by the page: a pad on whatever machine shows the station drives marty.

The page reads its pad with the Gamepad API and POSTs the whole state to /api/pad about 30
times a second (station/static/hud.js). BrowserPad turns those into pygame-controllers States,
so the recorder can't tell it from a USB pad. Every failure ends as a disconnect, which stops
the arm: no update for STALE_S (tab hidden, laptop shut, Wi-Fi gone) reads as unplugged.

One browser holds the pad: the first to send while nobody does. Another is refused until the
holder has been silent CLAIM_S (main.py's rule for clients), or says it's leaving.
"""
import math
import threading
import time

from pygame_controllers import BUTTONS
from pygame_controllers.state import State

STALE_S = 0.3     # no update this long: the pad is gone, the arm stops
CLAIM_S = 1.0     # the holder keeps the pad until silent this long
DEADZONE = 0.15   # as pygame_controllers.Pad


def _deadzone(value):
    """Zero inside the deadzone, then stretched back to the full -1..1 (as the pad library)."""
    magnitude = abs(value)
    if magnitude < DEADZONE:
        return 0.0
    return math.copysign(min(1.0, (magnitude - DEADZONE) / (1 - DEADZONE)), value)


def _state_from(msg):
    """A State from one update (raw browser axes: y down-positive). ValueError if malformed."""
    lx, ly, rx, ry = (float(v) for v in msg['axes'])
    if not all(math.isfinite(v) for v in (lx, ly, rx, ry)):
        raise ValueError('axes must be finite')
    sent = msg.get('buttons') or {}
    dx, dy = (int(v) for v in msg.get('dpad') or (0, 0))
    return State(left_x=_deadzone(lx), left_y=-_deadzone(ly), right_x=_deadzone(rx), right_y=-_deadzone(ry),
                 buttons={name: bool(sent.get(name)) for name in BUTTONS}, dpad=(dx, dy), connected=True)


class BrowserPad:
    """The pad-library interface (read, pressed, clear_presses, buzz, name) over the page's updates.
    update() runs on Flask's threads, the rest on the control loop: one lock guards it all."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self.holder = None        # the browser id driving, or None
        self.holder_host = None
        self._pad_name = None
        self._state = None        # the holder's newest State
        self._at = -math.inf      # when it arrived
        self._ready = False       # sticks read centered since this browser took the pad
        self._presses = set()
        self._buzz = 0

    def _release(self):
        self.holder = self.holder_host = self._pad_name = self._state = None
        self._ready = False
        self._presses.clear()
        self._buzz = 0

    def update(self, msg, host):
        """One update from a page: {'ok', 'driving', 'buzz'} (buzz: pulses for the page to play)."""
        browser = msg.get('browser')
        if not isinstance(browser, str) or not browser:
            return {'ok': False, 'error': 'no browser id', 'driving': False, 'buzz': 0}
        now = self._clock()
        with self._lock:
            if self.holder is not None and browser != self.holder and now - self._at <= CLAIM_S:
                return {'ok': True, 'driving': False, 'buzz': 0}
            if msg.get('connected') is False:
                if browser == self.holder:
                    self._release()
                return {'ok': True, 'driving': False, 'buzz': 0}
            try:
                state = _state_from(msg)
            except (KeyError, TypeError, ValueError) as e:
                return {'ok': False, 'error': f'bad pad update: {e}', 'driving': browser == self.holder, 'buzz': 0}
            if browser != self.holder:
                self._release()
                self.holder = browser
            self.holder_host = host
            self._pad_name = str(msg.get('name') or 'pad')
            self._state, self._at = state, now
            if (state.left_x, state.left_y, state.right_x, state.right_y) == (0, 0, 0, 0):
                self._ready = True  # seen here, not in read(): a centered update between reads still counts
            self._presses.update(p for p in msg.get('pressed') or () if p in BUTTONS)
            buzz, self._buzz = self._buzz, 0
            return {'ok': True, 'driving': True, 'buzz': buzz}

    def read(self):
        with self._lock:
            if self._state is None or self._clock() - self._at > STALE_S:
                if self._state is not None:  # gone: like an unplugged pad, start over when it's back
                    self._presses.clear()  # nothing pressed on a dead link fires later
                    self._ready = False
                    self._state = None
                return State(connected=False)
            s = self._state
            if not self._ready:
                return State(buttons=s.buttons, dpad=s.dpad, connected=True, ready=False)
            return State(left_x=s.left_x, left_y=s.left_y, right_x=s.right_x, right_y=s.right_y,
                         buttons=s.buttons, dpad=s.dpad, connected=True, ready=True)

    def pressed(self, name):
        with self._lock:
            if name in self._presses:
                self._presses.discard(name)
                return True
            return False

    def clear_presses(self):
        with self._lock:
            self._presses.clear()

    def buzz(self, pulses=1, **_):
        """Rumble on the holder's pad: goes out in its next reply (the page plays it)."""
        with self._lock:
            if self.holder is not None:
                self._buzz += pulses

    @property
    def name(self):
        with self._lock:
            return None if self.holder is None else f"{self._pad_name} on {self.holder_host}"


class PadSwitch:
    """The station's one pad: the USB pad while it is plugged in, else the browser's.
    The recorder sees one pad; presses and rumble go to whichever is driving, and a switch
    drops the other's pending presses (a Start from the old pad must not fire)."""

    def __init__(self, usb, browser):
        self.usb = usb            # a pygame_controllers.Pad, or None (--no-usb-pad)
        self.browser = browser    # a BrowserPad
        self._usb_live = False    # the USB pad was connected at the last read

    def _active(self):
        return self.usb if self._usb_live else self.browser

    def read(self):
        state = self.usb.read() if self.usb is not None else None
        live = bool(state is not None and state.connected)
        if live != self._usb_live:
            (self.browser if live else self.usb).clear_presses()
            self._usb_live = live
        return state if live else self.browser.read()

    def update(self, msg, host):
        """A page's pad update: refused while the USB pad drives."""
        if self._usb_live:
            return {'ok': True, 'driving': False, 'buzz': 0}
        return self.browser.update(msg, host)

    def pressed(self, name):
        return self._active().pressed(name)

    def clear_presses(self):
        self._active().clear_presses()

    def buzz(self, *args, **kwargs):
        self._active().buzz(*args, **kwargs)

    @property
    def name(self):
        return self._active().name

    @property
    def quit_requested(self):
        return bool(self.usb is not None and self.usb.quit_requested)

    def where(self):
        """Which pad drives, for the page: the station's USB pad, a browser (id and host), or none."""
        if self._usb_live:
            return {'where': 'station'}
        if self.browser.holder is not None:
            return {'where': 'browser', 'browser': self.browser.holder, 'host': self.browser.holder_host}
        return {'where': None}

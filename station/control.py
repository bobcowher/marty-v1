"""The station's control loop: the recorder ticks at the control rate on its own thread."""
import sys
import threading
import time
import traceback

from marty_gym.teleop import pad_info


def say(message):
    """One write per line, so status lines from different threads never share a line."""
    sys.stdout.write(message + '\n')
    sys.stdout.flush()


class SnapshotPad:
    """A pygame-controllers Pad that remembers the last state read, so the web page can
    show the station pad without a second reader. Everything else passes through."""

    def __init__(self, pad, log=say):
        self._pad = pad
        self._last = None
        self._log = log

    def read(self):
        state = self._pad.read()
        if not state.connected:  # the pad library itself says when one connects
            if self._last is None:
                self._log("No station pad yet: plug one in any time")
            elif self._last.connected:
                self._log("Station pad disconnected: plug one in any time")
        self._last = state
        return state

    def buzz(self, *args, **kwargs):
        """Rumble on its own thread: the pad library sleeps through the pulses (0.5-1.5 s),
        and the control loop going quiet that long stops a homing marty is doing for us."""
        threading.Thread(target=self._pad.buzz, args=args, kwargs=kwargs, daemon=True).start()

    def info(self):
        """pad_info() of the last read, or None before the first; plus where the pad is
        (BrowserPad.where) when the pad can say."""
        if self._last is None:
            return None
        info = pad_info(self._last, getattr(self._pad, 'name', None))
        where = getattr(self._pad, 'where', None)
        return {**info, **where()} if where else info

    def __getattr__(self, name):
        return getattr(self._pad, name)


class ControlLoop:
    """Calls recorder.tick() at hz on a thread. A tick that raises is printed and the loop
    carries on: one bad observation mustn't leave the station unable to drive. A TimeoutError
    means marty isn't answering: that's a one-line status, not a traceback, and the loop keeps
    polling until it answers."""

    def __init__(self, recorder, hz=20, robot='marty', log=say):
        self.recorder = recorder
        self.period = 1.0 / hz
        self.robot = robot
        self._log = log
        self._stop = threading.Event()
        self._thread = None
        self._last_error = None
        self._online = None  # unknown until the first tick

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        next_at = time.monotonic()
        while not self._stop.is_set():
            try:
                self.recorder.tick()
                self._last_error = None
                if self._online is not True:
                    self._log(f"Connected to {self.robot}")
                    self._online = True
            except TimeoutError:  # observe() waited 1 s with no state from main.py
                if self._online is not False:
                    self._log(f"Waiting for {self.robot} (is marty.service running?)...")
                    self._online = False
            except Exception as e:  # e.g. marty unreachable: observe() already waited 1 s
                if repr(e) != self._last_error:  # say each new problem once, not 20 times a second
                    traceback.print_exc()
                    self._last_error = repr(e)
            next_at = max(next_at + self.period, time.monotonic())
            self._stop.wait(max(0.0, next_at - time.monotonic()))

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join()

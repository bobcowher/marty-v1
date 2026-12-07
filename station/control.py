"""The station's control loop: the recorder ticks at the control rate on its own thread."""
import threading
import time
import traceback

from marty_gym.teleop import pad_info


class SnapshotPad:
    """A pygame-controllers Pad that remembers the last state read, so the web page can
    show the station pad without a second reader. Everything else passes through."""

    def __init__(self, pad):
        self._pad = pad
        self._last = None

    def read(self):
        self._last = self._pad.read()
        return self._last

    def info(self):
        """pad_info() of the last read, or None before the first."""
        return None if self._last is None else pad_info(self._last, getattr(self._pad, 'name', None))

    def __getattr__(self, name):
        return getattr(self._pad, name)


class ControlLoop:
    """Calls recorder.tick() at hz on a thread. A tick that raises is printed and the loop
    carries on: one bad observation mustn't leave the station unable to drive."""

    def __init__(self, recorder, hz=20):
        self.recorder = recorder
        self.period = 1.0 / hz
        self._stop = threading.Event()
        self._thread = None
        self._last_error = None

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        next_at = time.monotonic()
        while not self._stop.is_set():
            try:
                self.recorder.tick()
                self._last_error = None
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

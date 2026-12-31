"""Notice when the base's encoder reading moves while its motor doesn't.

The base encoder sits on an adjustable mount held by four bolts (2026-12-30). If the
mount or magnet shifts, every base angle after it is wrong, and so is the data recorded
with it. The old mount's reading jumped up to 16 degrees with the arm still, and nothing
said so for days.

A slip blocks new demos until it is dismissed on the station or the base is zeroed again.
It never stops the arm or a policy: it means bad data, not danger. It can't tell a slipped
sensor from a base that was pushed round.
"""
import json
import os
import time

from core.robot import ENCODER_COUNTS

SLIP_FILE = 'sensor_slip.json'  # in the working directory, like calibration.json
SLIP_DEG = 2.0    # good demos wobbled up to 1.3 with the motor still (2026-12-30)
SETTLE_S = 0.5    # after the motor stops: the reading is up to 0.2 s late, and the arm rocks
CONFIRM = 2       # readings in a row, so one bad read isn't a slip


class SensorWatch:

    def __init__(self, path=SLIP_FILE):
        self.path = path
        self.slip = self._load()  # {'moved': degrees or None, 'at': local time}, or None
        self._zero = None
        self._seen = None         # number of the last state looked at
        self._steps = None
        self._still_since = None
        self._reference = None    # the raw reading once the motor had been still a while
        self._off = 0             # readings in a row away from the reference

    def update(self, number, steps, raw, zero, now):
        """One look at the base. number: how many states the Mega has sent, so one state read
        twice counts once. True when it has just slipped."""
        if number == self._seen:
            return False
        self._seen = number
        if self._zero is not None and zero != self._zero and self.slip:
            self.clear()  # zeroed again: the angles are right from here
        self._zero = zero
        if steps != self._steps:
            self._steps = steps
            self._restart(now)
        if raw < 0 or now - self._still_since < SETTLE_S:
            return False
        if self._reference is None:
            self._reference = raw
        half = ENCODER_COUNTS // 2
        moved = ((raw - self._reference + half) % ENCODER_COUNTS - half) * 360 / ENCODER_COUNTS
        self._off = self._off + 1 if abs(moved) > SLIP_DEG else 0
        if self._off < CONFIRM:
            return False
        self._restart(now)
        first = self.slip is None
        if first:
            self.slip = {'moved': round(moved, 1), 'at': time.strftime('%Y-%m-%d %H:%M:%S')}
            self._save()
        print(f"BASE SENSOR: the reading moved {moved:+.1f} deg with the motor still")
        return first

    def clear(self):
        """Dismissed: whatever the sensor reads now is taken as right."""
        self.slip = None
        self._steps = None
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass
        except OSError as e:
            print(f"BASE SENSOR: can't remove {self.path}: {e}")

    def _restart(self, now):
        self._still_since, self._reference, self._off = now, None, 0

    def _load(self):
        try:
            with open(self.path) as f:
                slip = json.load(f)
            return {'moved': slip['moved'], 'at': slip['at']}
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            return {'moved': None, 'at': 'unknown'}  # cut off mid-write: there was a slip

    def _save(self):
        try:
            with open(self.path, 'w') as f:
                json.dump(self.slip, f)
        except OSError as e:
            print(f"BASE SENSOR: can't save {self.path}: {e}")

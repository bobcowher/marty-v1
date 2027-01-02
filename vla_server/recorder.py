"""Saves every policy run step by step, so an agent can look at why one failed.

One folder per run, named by this machine's local time:

    run.json       what ran and how it ended; no result while it runs (or if the server died)
    frames.mjpeg   the JPEG at every step, one after another, as marty sent them (the policy
                   looks at one in every execute_steps)
    steps.jsonl    a line per step: the joints, what the policy asked for, what the arm did

These are not demos: nothing here goes near the dataset. Recording must never cost a run
anything, so the server only names it and queues each step; a thread does everything that
touches the disk, and a slow or failing one loses recording, not steps.
"""
import json
import math
import os
import queue
import re
import shutil
import threading
import time
import traceback

STAMP = re.compile(r'\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d(-\d+)?')
STAMP_FORMAT = '%Y-%m-%d_%H-%M-%S'
STAMP_LEN = 19          # without the -2 of a taken name
QUEUE_STEPS = 200       # 10 s at 20 Hz, ~6 MB
MIN_FREE_BYTES = 20e9
DAY_S = 86400
POLL_S = 0.1


def _numbers(values):
    """values as JSON: None for no values, and for any that isn't a number."""
    if values is None:
        return None
    return [round(float(v), 3) if math.isfinite(v) else None for v in values]


class Recording:
    """One run being saved. step() and finish() return at once and never raise.
    check(): raises if there's no room to record; the writer calls it first.
    saved: False once it turns out that nothing of this run could be kept."""

    def __init__(self, root, name, meta, check=lambda: None):
        self.name = name
        self.saved = True
        self._folder = os.path.join(root, name)
        self._check = check
        self._meta = meta
        self._queue = queue.Queue(maxsize=QUEUE_STEPS)
        self._last = None
        self._ended = threading.Event()
        self._t0 = None
        self._offset = 0
        self._dropped = 0       # counted by the control loop (queue full)
        self._unsaved = 0       # counted by the writer (disk failing)
        self._thread = threading.Thread(target=self._write, daemon=True)
        self._thread.start()

    def step(self, n, obs, info, asked, after):
        """Step n: the policy was given obs and info, and asked for an action; after is the
        info that came back, which says what the arm was really sent."""
        try:
            self._queue.put_nowait(self._row(n, obs, info, asked, after))
        except queue.Full:
            self._dropped += 1
        except Exception:
            self._dropped += 1
            traceback.print_exc()

    def finish(self, result, steps, obs, info):
        """The run is over; obs and info are the newest observation (None if there never was one)."""
        try:
            if obs is not None and info and info.get('jpeg'):
                self._last = self._row(steps, obs, info, None, {})
        except Exception:
            traceback.print_exc()
        self._meta = {**self._meta, 'result': result, 'steps': steps}
        self._ended.set()

    def join(self, timeout=None):
        self._thread.join(timeout)

    def writing(self):
        return self._thread.is_alive()

    def _row(self, n, obs, info, asked, after):
        # Only small things are queued: obs also holds the decoded picture, 20 times its JPEG
        t = info['state_t']
        if self._t0 is None:
            self._t0 = t
        joints = _numbers(obs['joint_pos'])
        return {'step': n, 't': round(t - self._t0, 3), 'frame_age_ms': round(info['frame_age_ms'], 1),
                'joints': joints[:5], 'gripper': joints[5], 'asked': _numbers(asked),
                'applied': _numbers(after.get('applied_action')), 'driver': after.get('action_source')}, info['jpeg']

    def _write(self):
        try:
            os.makedirs(os.path.dirname(self._folder), exist_ok=True)
            self._check()
            os.mkdir(self._folder)
            self._write_meta()
        except Exception as e:
            self.saved = False
            print(f"Not recording {self.name}: {e}", flush=True)
            return      # the queue fills and then drops: nobody is waiting on it
        seconds, broken = 0.0, False

        def save(item):
            nonlocal seconds, broken
            if broken:
                self._unsaved += 1
                return
            try:
                self._save(*item, frames, steps)
                seconds = item[0]['t']
            except Exception as e:
                broken = True
                self._unsaved += 1
                print(f"Recording {self.name} stopped: {e}", flush=True)

        try:
            with open(os.path.join(self._folder, 'frames.mjpeg'), 'wb') as frames, \
                    open(os.path.join(self._folder, 'steps.jsonl'), 'w') as steps:
                while True:
                    ended = self._ended.is_set()    # before looking: nothing is queued after it
                    try:
                        save(self._queue.get(timeout=0 if ended else POLL_S))
                    except queue.Empty:
                        if ended:
                            break
                if self._last is not None:
                    save(self._last)
            self._meta = {**self._meta, 'seconds': seconds, 'dropped': self._dropped + self._unsaved}
            self._write_meta()
        except Exception as e:
            print(f"Recording {self.name} not finished: {e}", flush=True)

    def _save(self, row, jpeg, frames, steps):
        frames.write(jpeg)
        frames.flush()      # before its line, so no line points past the end of the file
        steps.write(json.dumps({**row, 'frame': [self._offset, len(jpeg)]}) + '\n')
        steps.flush()
        self._offset += len(jpeg)

    def _write_meta(self):
        path = os.path.join(self._folder, 'run.json')
        with open(path + '.part', 'w') as f:
            json.dump(self._meta, f)
        os.replace(path + '.part', path)


class RunRecorder:
    """Starts a Recording per run under root and deletes those older than keep_days (0: off)."""

    def __init__(self, root, keep_days=7.0, min_free=MIN_FREE_BYTES, now=time.time, free=None):
        self.root = root
        self.keep_days = keep_days
        self._min_free = min_free
        self._now = now
        self._free = free or (lambda: shutil.disk_usage(root).free)
        self._current = None
        self._stamp, self._same = None, 0   # the last name given, and how many runs have had it

    def start(self, run, model):
        """A Recording of run (the server's record of it), or None when recording is off."""
        if self.keep_days <= 0:
            return None
        self._current = Recording(self.root, self._name(), {
            'task': run['text'], 'source': run['source'], 'model': model,
            'execute_steps': run['execute_steps'], 'started': run['started'],
            'result': None, 'steps': None, 'seconds': None, 'dropped': 0}, self._check_room)
        return self._current

    def _check_room(self):
        if self._free() < self._min_free:
            raise OSError(f"under {self._min_free / 1e9:.0f} GB free")

    def _name(self):
        stamp = time.strftime(STAMP_FORMAT, time.localtime(self._now()))
        self._same = self._same + 1 if stamp == self._stamp else 1
        self._stamp = stamp
        return stamp if self._same == 1 else f'{stamp}-{self._same}'

    def sweep(self):
        """Delete expired runs. Anything not named like a run, or still being written, stays."""
        if self.keep_days <= 0 or not os.path.isdir(self.root):
            return
        oldest = self._now() - self.keep_days * DAY_S
        for entry in os.scandir(self.root):
            if not STAMP.fullmatch(entry.name) or not entry.is_dir(follow_symlinks=False):
                continue
            if self._current is not None and self._current.name == entry.name and self._current.writing():
                continue
            try:
                started = time.mktime(time.strptime(entry.name[:STAMP_LEN], STAMP_FORMAT))
            except (ValueError, OverflowError):
                continue
            if started < oldest:
                try:
                    shutil.rmtree(entry.path)
                except OSError as e:
                    print(f"Couldn't delete the recording {entry.name}: {e}", flush=True)

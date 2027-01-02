"""Run recordings, read from the folder the VLA server writes them to (vla_server/recorder.py).
Read-only: that server deletes the old ones."""
import json
import os
import time

from vla_server.recorder import STAMP, STAMP_LEN

MAX_GAP_S = 2.0   # play() never waits longer between two frames


def _order(name):
    """Names sort by time, then by the number a second run in one second gets (-2 before -10)."""
    return name[:STAMP_LEN], int(name[STAMP_LEN + 1:] or 1)


class RunStore:
    """The recordings under root. Everything raises KeyError for a run or step there isn't."""

    def __init__(self, root):
        self.root = root

    def list(self):
        """Every run's run.json plus its 'name', newest first. result is None for one without an end."""
        try:
            names = [n for n in os.listdir(self.root) if STAMP.fullmatch(n)]
        except OSError:
            return []       # nothing recorded yet
        runs = []
        for name in sorted(names, key=_order, reverse=True):
            try:
                runs.append(self._meta(name))
            except KeyError:
                pass        # not a run, or deleted just now
        return runs

    def get(self, name):
        """One run, with its 'steps'."""
        return {**self._meta(name), 'steps': self._steps(name)}

    def frame(self, name, step):
        """The JPEG the policy acted on at step."""
        for s in self._steps(name):
            if s['step'] == step:
                return self._read(name, s)
        raise KeyError(step)

    def play(self, name, sleep=time.sleep):
        """Every frame in order, waiting between them as long as the run did."""
        steps = self._steps(name)
        before = steps[0]['t'] if steps else 0.0
        for s in steps:
            sleep(min(max(s['t'] - before, 0.0), MAX_GAP_S))
            before = s['t']
            yield self._read(name, s)

    def _path(self, name, file):
        if not STAMP.fullmatch(name):   # the only way a name gets into a path
            raise KeyError(name)
        return os.path.join(self.root, name, file)

    def _meta(self, name):
        try:
            with open(self._path(name, 'run.json')) as f:
                return {**json.load(f), 'name': name}
        except (OSError, ValueError, TypeError):
            raise KeyError(name) from None

    def _steps(self, name):
        steps = []
        try:
            with open(self._path(name, 'steps.jsonl')) as f:
                for line in f:
                    try:
                        steps.append(json.loads(line))
                    except ValueError:
                        pass    # the last line, cut short by a crash or still being written
        except OSError:
            self._meta(name)    # KeyError unless the run is there and just has no steps
        return steps

    def _read(self, name, step):
        try:
            with open(self._path(name, 'frames.mjpeg'), 'rb') as f:
                offset, size = step['frame']
                f.seek(offset)
                return f.read(size)
        except OSError:
            raise KeyError(name) from None

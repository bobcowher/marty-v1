"""Linked tasks: a task and the one that undoes it, e.g. stack the cubes / take them apart, so
putting the scene back can be recorded as a demo too. The pad's bottom face button swaps
between them (station/recorder.py).

Kept in linked_tasks.json in the recording root as [[task, task], ...], read on every use.
Tasks match by folder name (Dataset.task_slug), so case and punctuation don't matter.
"""
import json
import os
import threading

from marty_v1_data import Dataset

LINKS_FILE = 'linked_tasks.json'
MAX_TASK_CHARS = 200  # core.session's: main.py refuses a longer task

slug = Dataset.task_slug


class TaskLinks:

    def __init__(self, root):
        self.path = os.path.join(root, LINKS_FILE)
        self._lock = threading.Lock()  # the page's requests come in on their own threads

    def partner(self, task):
        """The task linked to this one, or None. ValueError if the file can't be read."""
        for a, b in self._read():
            if slug(task) == slug(a):
                return b
            if slug(task) == slug(b):
                return a
        return None

    def link(self, a, b):
        """Link two tasks, replacing any link either had. They needn't have demos yet."""
        a, b = a.strip(), b.strip()
        if not slug(a) or not slug(b):
            raise ValueError("both tasks need a name")
        if slug(a) == slug(b):
            raise ValueError("a task can't be linked to itself")
        if max(len(a), len(b)) > MAX_TASK_CHARS:
            raise ValueError(f"a task can be at most {MAX_TASK_CHARS} characters")
        with self._lock:
            self._write(self._without(self._read(), a, b) + [[a, b]])

    def unlink(self, task):
        with self._lock:
            self._write(self._without(self._read(), task))

    def rename(self, old, new):
        """Follow a renamed task (old: its folder). One merged into a task that has a link of
        its own, or into its own partner, loses its link."""
        with self._lock:
            pairs = self._read()
            old_pair = next((p for p in pairs if slug(old) in map(slug, p)), None)
            if old_pair is None:
                return
            other = old_pair[1] if slug(old_pair[0]) == slug(old) else old_pair[0]
            rest = [p for p in pairs if p is not old_pair]
            if slug(other) != slug(new) and not any(slug(new) in map(slug, p) for p in rest):
                rest.append([new.strip(), other])
            self._write(rest)

    @staticmethod
    def _without(pairs, *tasks):
        gone = {slug(t) for t in tasks}
        return [p for p in pairs if not gone & {slug(p[0]), slug(p[1])}]

    def _read(self):
        try:
            with open(self.path) as fh:
                return [[str(a), str(b)] for a, b in json.load(fh)]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError) as e:
            raise ValueError(f"can't read {self.path}: {e}") from None

    def _write(self, pairs):
        os.makedirs(os.path.dirname(self.path) or '.', exist_ok=True)
        tmp = f"{self.path}.tmp"
        with open(tmp, 'w') as fh:
            json.dump(pairs, fh, indent=2)
        os.replace(tmp, self.path)

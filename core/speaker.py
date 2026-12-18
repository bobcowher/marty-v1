"""Marty's speaker volume.

The MAX98357A amp has no volume of its own; ~/.asoundrc on marty puts a software volume
named "Speaker" in front of it. The level is kept in LEVEL_FILE and applied at startup.
Nothing here blocks the caller (main.py's arm loop): amixer and the beep run on a thread.
"""
import math
import os
import struct
import subprocess
import threading
import wave

CARD = 'MAX98357A'
CONTROL = 'Speaker'
DEFAULT = 40   # percent; Robert's pick (2026-12-14)
LEVEL_FILE = os.path.expanduser('~/.config/marty/speaker_volume')
BEEP_FILE = os.path.expanduser('~/.cache/marty-voice/beep.wav')


def amixer_set(level):
    """Set the "Speaker" control. The control only exists once something has played
    through it since boot, so on failure play a moment of silence and try again."""
    cmd = ['amixer', '-q', '-M', '-c', CARD, 'sset', CONTROL, f'{level}%']
    if subprocess.run(cmd, capture_output=True, timeout=5).returncode != 0:
        subprocess.run(['aplay', '-q', '-d', '1', '-f', 'S16_LE', '-r', '48000', '-c', '2', '/dev/zero'],
                       capture_output=True, timeout=5)
        subprocess.run(cmd, capture_output=True, timeout=5)


def play_beep():
    """A short 660 Hz beep on the default output (through the "Speaker" volume)."""
    if not os.path.exists(BEEP_FILE):
        rate, n = 48000, 9600   # 0.2 s
        os.makedirs(os.path.dirname(BEEP_FILE), exist_ok=True)
        with wave.open(BEEP_FILE, 'wb') as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
            ramp = 960
            w.writeframes(b''.join(
                struct.pack('<h', int(0.5 * 32767 * math.sin(2 * math.pi * 660 * i / rate)
                                      * min(1, i / ramp, (n - i) / ramp))) for i in range(n)))
    subprocess.run(['aplay', '-q', BEEP_FILE], capture_output=True, timeout=5)


def _background(work):
    threading.Thread(target=work, daemon=True).start()


class Speaker:
    def __init__(self, path=LEVEL_FILE, apply=amixer_set, beep=play_beep, start=_background):
        self._path, self._apply, self._beep, self._start = path, apply, beep, start
        self._lock = threading.Lock()   # one amixer at a time; each applies the latest level
        self.level = self._load()
        self._start(self._sync)

    def _load(self):
        try:
            with open(self._path) as f:
                level = int(f.read().strip())
            return level if 0 <= level <= 100 else DEFAULT
        except (OSError, ValueError):
            return DEFAULT

    def _sync(self, beep=False):
        with self._lock:
            level = self.level
            try:
                self._apply(level)
                if beep:
                    self._beep()
            except Exception as e:   # a missing amixer must never take down main.py
                print(f"SPEAKER: setting {level}% failed: {e!r}")

    def set(self, level):
        """Set the volume (percent); None, or an error string. Returns at once."""
        if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= 100:
            return 'volume must be a whole number 0-100'
        self.level = level
        self._start(lambda: (self._save(level), self._sync(beep=True)))
        return None

    def _save(self, level):
        try:
            os.makedirs(os.path.dirname(self._path) or '.', exist_ok=True)
            with open(self._path, 'w') as f:
                f.write(f'{level}\n')
        except OSError as e:
            print(f"SPEAKER: couldn't save {level}%: {e!r}")

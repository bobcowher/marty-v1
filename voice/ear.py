"""Marty's ear: the wake word in the webcam's mic.

Vosk (offline, CPU) is held to a one-word grammar: every utterance it hears is either the
wake word or "something else", which is what keeps a general recogniser from firing on
talk that merely sounds like it. Audio is 16 kHz 16-bit mono from `arecord`, so the only
capture dependency is alsa-utils.
"""
import json
import os
import subprocess

WAKE = 'marty'
RATE = 16000
CHUNK = 3200   # bytes: 0.2 s
MODEL_DIR = os.path.expanduser('~/.local/share/vosk/vosk-model-small-en-us-0.15')


class Ear:
    """Hears one of a few words (the wake word; or the control words) and nothing else."""

    def __init__(self, wake=WAKE, model_dir=MODEL_DIR, lib=None):
        if lib is None:
            import vosk as lib
        lib.SetLogLevel(-1)
        self.words = (wake,) if isinstance(wake, str) else tuple(wake)
        self.conf = None   # confidence of the last word heard
        self._rec = lib.KaldiRecognizer(lib.Model(model_dir), RATE, json.dumps([*self.words, '[unk]']))
        self._rec.SetWords(True)

    def feed(self, chunk):
        """The word heard if the utterance that just ended was one of them, else None."""
        if not self._rec.AcceptWaveform(chunk):
            return None
        words = json.loads(self._rec.Result()).get('result') or []
        hit = next((w for w in words if w['word'] in self.words), None)
        if hit is not None:
            self.conf = hit['conf']
        return hit['word'] if hit else None

    def in_recording(self, audio):
        """The words heard in a finished recording (a fresh listen each time)."""
        self._rec.Reset()
        heard = [w for i in range(0, len(audio), CHUNK) if (w := self.feed(audio[i:i + CHUNK]))]
        self._rec.Reset()
        return heard


class Mic:
    """arecord's output as fifths of a second. A webcam unplugged mid-run ends it."""

    def __init__(self, stdout, device='plughw:CARD=C920'):
        self.source, self.device = stdout, device
        self._fd = stdout.fileno()

    def read(self):
        """The next ≤0.2 s of audio; b'' once arecord has stopped."""
        return self.source.read(CHUNK)

    def drain(self):
        """Throw away audio recorded so far (marty was speaking: that is its own voice)."""
        os.set_blocking(self._fd, False)
        try:
            while self.source.read(65536):
                pass
        except BlockingIOError:
            pass
        finally:
            os.set_blocking(self._fd, True)


def arecord(popen=subprocess.Popen):
    """Start arecord on the webcam's mic and return its Mic."""
    cmd = ['arecord', '-q', '-D', 'plughw:CARD=C920', '-r', str(RATE), '-f', 'S16_LE', '-c', '1', '-t', 'raw']
    return Mic(popen(cmd, stdout=-1, bufsize=0).stdout, device=cmd[3])

"""Marty's ear: the webcam's mic, and a recogniser held to a short list of words.

Vosk (offline, CPU) picks the closest match from its list, so the list must offer lookalikes:
with only "marty" to pick from, "party", "mighty" and "mommy" were all "marty". With them, and
with the name required on its own (or with a control word, "marty, stop"), an hour of read
speech woke marty 0 times instead of 16, and clean "marty"s were heard as often (2026-12-15).
Audio is 16 kHz 16-bit mono from `arecord`, so the only capture dependency is alsa-utils.
"""
import json
import os
import subprocess
import time

WAKE = 'marty'
CONTROL = ('stop', 'home')
POLITE = ('hey', 'go', 'please', 'now')   # may come with the name or a control word
LOOKALIKES = ('party', 'smarty', 'mighty', 'martin', 'mark', 'smart', 'march', 'marry', 'start', 'started',
              'money', 'morning', 'part', 'mommy', 'body', 'already', 'more', 'my', 'tea',
              'top', 'hope', 'shop', 'step', 'so', 'to', 'the', 'and')
WAKE_WORDS = (WAKE, *CONTROL, *POLITE, *LOOKALIKES)
RATE = 16000
CHUNK = 3200   # bytes: 0.2 s
SETTLE_S = 0.25   # arecord hands audio on this long after it was heard
MODEL_DIR = os.path.expanduser('~/.local/share/vosk/vosk-model-small-en-us-0.15')


def addressed(words):
    """What an utterance asks of marty: 'stop', 'home', 'wake' (just the name), or None."""
    if WAKE not in words or not set(words) <= {WAKE, *CONTROL, *POLITE}:
        return None
    control = next((w for w in CONTROL if w in words), None)
    if control:
        return control
    return 'wake' if set(words) <= {WAKE, 'hey'} else None


class Ear:
    """Hears words from a list; anything else is '[unk]'."""

    def __init__(self, words=WAKE_WORDS, model_dir=MODEL_DIR, lib=None):
        if lib is None:
            import vosk as lib
        lib.SetLogLevel(-1)
        self._rec = lib.KaldiRecognizer(lib.Model(model_dir), RATE, json.dumps([*words, '[unk]']))
        self._rec.SetWords(True)

    @staticmethod
    def _words(result):
        return [w['word'] for w in json.loads(result).get('result') or []]

    def feed(self, chunk):
        """The words of the utterance that just ended; [] while one is going or it's quiet."""
        return self._words(self._rec.Result()) if self._rec.AcceptWaveform(chunk) else []

    def reset(self):
        """Forget the utterance in progress."""
        self._rec.Reset()

    def in_recording(self, audio):
        """All the words in a finished recording, the last one included even with no pause after."""
        self.reset()
        words = [w for i in range(0, len(audio), CHUNK) for w in self.feed(audio[i:i + CHUNK])]
        words += self._words(self._rec.FinalResult())
        self.reset()
        return words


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
        time.sleep(SETTLE_S)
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

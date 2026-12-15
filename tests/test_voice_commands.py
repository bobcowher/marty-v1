"""voice.commands: a spoken command after the wake word, heard and carried out."""
import io
import wave

import numpy as np

from voice import chime_wav
from voice.commands import Commander, Recorder, understand


def pcm(seconds, loud=True, rate=16000):
    return (np.full(int(seconds * rate), 0.3 if loud else 0.0005) * 32767).astype('<i2').tobytes()


# ---- Recorder: the command is over after a pause ------------------------------------------------

def test_recorder_ends_after_a_pause_and_ignores_the_pause_before_you_start():
    r = Recorder()
    kept = b''
    first = pcm(0.2, loud=False)
    assert not r.done(first) and r.take(first) == b''     # you haven't started yet
    for loud in (True, True, True, True, True, False, False, False, False):
        chunk = pcm(0.2, loud=loud)
        assert not r.done(chunk)
        kept += r.take(chunk)
    assert r.done(b'') is False                    # an empty chunk decides nothing
    assert r.done(pcm(0.2, loud=False)) is True    # a second of quiet ends it
    assert r.take(pcm(0.2)) == b''                 # nothing more is kept
    assert len(kept) == len(pcm(1.8))              # your words and the pause; the quiet before is not kept


def test_recorder_gives_up_when_nothing_is_said():
    r = Recorder()
    for _ in range(14):
        assert not r.done(pcm(0.2, loud=False))
    assert r.done(pcm(0.2, loud=False))            # 3 s of quiet: given up
    assert r.done(b'') is True and r.take(pcm(0.2)) == b''


# ---- understand --------------------------------------------------------------------------------

def test_control_words_win_over_the_transcript():
    class Says:
        def __init__(self, text):
            self.text = text

        def __call__(self, audio):
            return self.text
    assert understand(b'', Says('so'), ['stop']) == {'kind': 'stop'}
    assert understand(b'', Says('go home'), ['home']) == {'kind': 'home'}
    assert understand(b'', Says('put the tape measure on the orange cube'), []) == {
        'kind': 'run', 'text': 'put the tape measure on the orange cube'}
    assert understand(b'', Says(''), []) is None          # nothing made sense


# ---- Commander ---------------------------------------------------------------------------------

class FakeMic:
    def __init__(self, chunks):
        self.chunks, self.drained = list(chunks), 0

    def read(self):
        return self.chunks.pop(0) if self.chunks else b''

    def drain(self):
        self.drained += 1


def commander(sent):
    calls, heard = [], []

    def post(path, body):
        calls.append((path, body))
        return {'ok': True}
    def transcribe(audio):
        heard.append(len(audio))
        return sent
    c = Commander(transcribe, lambda audio: [], post=post)
    c.heard = heard
    return c, calls


def test_commander_runs_what_it_heard():
    c, calls = commander('put the tape measure on the orange cube')
    said = []
    c(FakeMic([pcm(0.2), pcm(0.2), pcm(0.2, False)]), said.append)
    assert said == ['put the tape measure on the orange cube']
    assert c.heard == [len(pcm(0.6))]        # both spoken chunks (from the first one on) and the pause
    assert calls == [('/api/vla/run', {'text': 'put the tape measure on the orange cube', 'source': 'voice'})]


def test_commander_stops_and_homes():
    c, calls = commander('so')
    c.control = lambda audio: ['stop']
    said = []
    c(FakeMic([pcm(0.2), pcm(0.2, False)]), said.append)
    assert calls == [('/api/vla/stop', None)] and said == ['Stopping.']


def test_commander_says_when_it_didnt_catch_it_or_lab_refused():
    c, calls = commander('')
    said = []
    c(FakeMic([pcm(0.2), pcm(0.2, False)]), said.append)
    assert said == ["I didn't catch that."] and calls == []


def test_commander_tells_you_why_lab_wouldnt_run():
    def post(path, body):
        return {'ok': False, 'error': 'no model loaded'}
    said = []
    Commander(lambda a: 'grab the green tape', lambda a: [], post=post)(FakeMic([pcm(0.2), pcm(0.2, False)]), said.append)
    assert said == ['grab the green tape', "I can't: no model loaded."]


# ---- chime -------------------------------------------------------------------------------------

def test_chime_is_a_short_wave_file():
    with wave.open(io.BytesIO(chime_wav())) as w:
        assert w.getnchannels() == 1 and w.getframerate() == 22050 and 0.1 < w.getnframes() / 22050 < 0.5

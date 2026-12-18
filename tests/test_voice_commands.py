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
    assert len(kept) == len(pcm(2.0))              # the moment before, your words, and the pause


def test_recorder_gives_up_when_nothing_is_said():
    r = Recorder()
    for _ in range(14):
        assert not r.done(pcm(0.2, loud=False))
    assert r.done(pcm(0.2, loud=False))            # 3 s of quiet: given up
    assert r.done(b'') is True and r.take(pcm(0.2)) == b''


def test_the_quiet_start_of_a_word_is_kept():
    # "stop" starts with a quiet s: cut off, it was heard as "top" or nothing (2026-12-15)
    r, kept = Recorder(), b''
    chunks = [np.full(3200 // 2, n, '<i2').tobytes() for n in (1, 2, 3)] + [pcm(0.2)]
    for chunk in chunks:
        assert not r.done(chunk)
        kept += r.take(chunk)
    assert kept == b''.join(chunks[1:])


# ---- understand --------------------------------------------------------------------------------

def understood(words, text, running=False):
    return understand(b'', lambda audio: text, words, running)


def test_a_control_word_on_its_own_is_the_command():
    assert understood(['stop'], 'so') == ('stop', None)
    assert understood(['go', 'home'], 'Go home.') == ('home', None)
    assert understood([], 'Stop!') == ('stop', None)               # vosk missed it, whisper didn't
    assert understood([], 'Go home.') == ('home', None)
    assert understood([], 'Stop moving.') == ('stop', None)        # not a task to run


def test_a_control_word_inside_a_task_is_part_of_the_task():
    # "on top" sounds like "stop"; tasks may even say it
    text = 'Put the black block on top of the stop sign.'
    assert understood(['put', '[unk]', 'stop', '[unk]'], text) == ('run', text.rstrip('.'))


def test_nothing_understood():
    assert understood([], '') is None and understood(['[unk]'], ' ... ') is None


def test_during_a_run_any_stop_from_either_recogniser_counts_and_nothing_else():
    assert understood(['[unk]', 'stop', '[unk]'], 'so', running=True) == ('stop', None)
    assert understood(['[unk]'], 'Okay, stop right there.', running=True) == ('stop', None)
    assert understood(['[unk]'], 'that when you', running=True) is None


# ---- Commander ---------------------------------------------------------------------------------

class FakeMic:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def read(self):
        return self.chunks.pop(0) if self.chunks else b''


class Lab:
    def __init__(self, state='idle', replies=None):
        self.state, self.replies, self.posts = state, replies or {}, []

    def __call__(self, path, body=None):
        if path == '/api/vla/status':
            return {'ok': True, 'state': self.state} if self.state else {'ok': False, 'error': 'down'}
        self.posts.append((path, body))
        return self.replies.get(path, {'ok': True})


def command(lab, text='', words=()):
    said, heard = [], []

    def transcribe(audio):
        heard.append(len(audio))
        return text
    Commander(transcribe, lambda audio: list(words), lab).listen(
        FakeMic([pcm(0.2), pcm(0.2), pcm(0.2, False)]), said.append)
    return said, heard


def test_a_task_is_repeated_and_run():
    lab = Lab()
    said, heard = command(lab, 'Grab the green tape.')
    assert said == ['Grab the green tape'] and heard == [len(pcm(0.6))]   # from the first spoken chunk on
    assert lab.posts == [('/api/vla/run', {'text': 'Grab the green tape', 'source': 'voice'})]


def test_the_run_starts_before_marty_speaks():
    log = []

    def lab(path, body=None):
        log.append(path)
        return {'ok': True, 'state': 'idle'}
    Commander(lambda audio: 'Grab the tape', lambda audio: [], lab).listen(
        FakeMic([pcm(0.2), pcm(0.2, False)]), log.append)
    assert log == ['/api/vla/status', '/api/vla/run', 'Grab the tape']


def test_stop_stops_before_speaking_and_home_stops_first():
    lab = Lab('running')
    assert command(lab, words=['stop'])[0] == ['Stopping.'] and lab.posts == [('/api/vla/stop', {})]
    lab = Lab('running')
    assert command(lab, words=['home'])[0] == ['Going home.']
    assert lab.posts == [('/api/vla/stop', {}), ('/api/home', {})]


def test_a_stop_that_did_not_get_through_is_not_called_stopping():
    lab = Lab('running', {'/api/vla/stop': {'ok': False, 'error': 'lab not reachable'}})
    assert command(lab, words=['stop'])[0] == ["I can't: lab not reachable."]


def test_marty_stays_quiet_during_a_run_unless_told_to_stop():
    lab = Lab('running')
    assert command(lab, 'that when you', ['[unk]'])[0] == [] and lab.posts == []


def test_marty_says_when_it_didnt_catch_it_or_lab_refused():
    assert command(Lab(), '')[0] == ["I didn't catch that."]
    lab = Lab(replies={'/api/vla/run': {'ok': False, 'error': 'no model loaded'}})
    assert command(lab, 'Grab the tape')[0] == ["I can't: no model loaded."]


# ---- chime -------------------------------------------------------------------------------------

def test_chime_is_a_short_wave_file():
    with wave.open(io.BytesIO(chime_wav())) as w:
        assert w.getnchannels() == 1 and w.getframerate() == 22050 and 0.1 < w.getnframes() / 22050 < 0.5

"""voice.ear / voice.serve: marty's ear (wake word on the webcam mic) and the voice service.
No vosk or mic here: the recognizer and the audio stream are fakes."""
import io
import json
import os
import threading
import time
import types

import pytest

from voice.ear import CHUNK, RATE, Ear, Mic, arecord
from voice.link import VoicePublisher
from voice.serve import REPLY, Voice, published, serve


# ---- Ear --------------------------------------------------------------------------------------

class FakeVosk:
    """vosk as Ear uses it: one recognizer, fed chunks; `outcomes` is what each feed returns
    (None: utterance still going; else the JSON of a finished one)."""

    def __init__(self, outcomes):
        self.outcomes, self.built, self.fed = list(outcomes), {}, []
        vosk = self

        class KaldiRecognizer:
            def __init__(self, model, rate, grammar):
                vosk.built = {'model': model, 'rate': rate, 'grammar': json.loads(grammar)}

            def SetWords(self, on):
                pass

            def AcceptWaveform(self, chunk):
                vosk.fed.append(chunk)
                vosk.last = vosk.outcomes.pop(0)
                return vosk.last is not None

            def Result(self):
                return vosk.last
        self.KaldiRecognizer = KaldiRecognizer

    def Model(self, path):
        return path

    def SetLogLevel(self, level):
        pass


def test_ear_hears_only_the_wake_word_with_its_confidence():
    vosk = FakeVosk([None,                                   # still talking
                     '{"text":"unk","result":[{"word":"unk","conf":1.0}]}',   # something else
                     '{"text":"marty","result":[{"word":"marty","conf":0.83}]}'])
    ear = Ear(model_dir='model', lib=vosk)
    assert ear.feed(b'a') is None and ear.feed(b'b') is None
    assert ear.feed(b'c') == 'marty' and ear.conf == pytest.approx(0.83)
    assert vosk.fed == [b'a', b'b', b'c']
    assert vosk.built == {'model': 'model', 'rate': RATE, 'grammar': ['marty', '[unk]']}
    assert CHUNK == 3200   # 0.2 s of 16 kHz 16-bit mono


# ---- Mic --------------------------------------------------------------------------------------

def pipe_mic():
    r, w = os.pipe()
    return Mic(os.fdopen(r, 'rb', buffering=0)), w


def test_mic_reads_the_next_fifth_of_a_second_and_reports_a_dead_mic():
    mic, w = pipe_mic()
    os.write(w, b'x' * (CHUNK + 5))
    assert mic.read() == b'x' * CHUNK
    assert mic.read() == b'x' * 5
    os.close(w)
    assert mic.read() == b''          # arecord ended


def test_mic_drains_what_was_recorded_while_marty_spoke():
    # Marty's own voice lands in the mic while it speaks: that audio must not be heard.
    mic, w = pipe_mic()
    os.write(w, b'marty-own-voice')
    mic.drain()
    os.write(w, b'fresh')
    assert mic.read() == b'fresh'
    os.close(w)


def test_arecord_runs_the_webcam_mic_at_16_khz_mono():
    seen = {}

    def popen(cmd, **kw):
        seen.update(cmd=cmd, **kw)
        return types.SimpleNamespace(stdout=os.fdopen(os.pipe()[0], 'rb', buffering=0))
    mic = arecord(popen)
    assert seen['cmd'] == ['arecord', '-q', '-D', 'plughw:CARD=C920',  '-r', str(RATE), '-f', 'S16_LE', '-c', '1', '-t', 'raw']
    assert seen['stdout'] == -1 and seen['bufsize'] == 0    # raw pipe: what's written is what's read


# ---- serve ------------------------------------------------------------------------------------

class FakeEar:
    def __init__(self, hits):
        self.hits, self.fed, self.conf = hits, [], 0.91

    def feed(self, chunk):
        self.fed.append(chunk)
        return 'marty' if chunk in self.hits else None


def run_until_closed(mic, w, step):
    """In a thread: `step` runs once marty has spoken and drained its own voice from the mic;
    it writes what robert says (or closes the pipe); then the pipe closes once marty replied."""
    real_drain, drained = mic.drain, threading.Event()

    def drain():
        real_drain()
        drained.set()
    mic.drain = drain

    def run():
        drained.wait()
        step()
        os.close(w)
    threading.Thread(target=run, daemon=True).start()


def test_serve_answers_the_wake_word_and_never_hears_its_own_voice():
    said = []
    ear = FakeEar({b'wake': 0.91})
    mic, w = pipe_mic()
    os.write(w, b'quiet')
    run_until_closed(mic, w, lambda: os.write(w, b'wake'))
    def say(text):
        said.append(text)
        if len(said) == 1:
            os.write(w, b'wake')      # marty's speaker, as its own mic hears it
    published = ['Base joint home']
    serve(ear, mic, say, lambda: [published.pop(0)] if published else [])
    assert said == ['Base joint home', REPLY]
    assert ear.fed == [b'quiet', b'wake']   # the first wake (marty's own voice) was drained; robert's was heard


def test_serve_stays_quiet_without_the_wake_word():
    said = []
    mic, w = pipe_mic()
    os.write(w, b'quiet')
    os.close(w)
    serve(FakeEar({}), mic, said.append, lambda: [])
    assert said == []


def test_serve_ends_when_the_mic_does_so_systemd_restarts_it():
    mic, w = pipe_mic()
    os.close(w)
    assert serve(FakeEar({}), mic, list.append, lambda: []) is None


def test_published_lists_what_main_py_sent_since_last_asked():
    pub = VoicePublisher(0)   # picks a free port
    due = published(pub.port)
    time.sleep(0.3)   # a SUB connects on its own time
    pub.say('Base joint home')
    pub.say('Elbow joint min limit')
    time.sleep(0.3)
    assert due() == ['Base joint home', 'Elbow joint min limit']
    assert due() == []


def test_voice_logs_what_it_hears_and_what_it_says():
    said, log = [], []
    v = Voice(FakeEar({b'wake': 0.91}), said.append, log=log.append)
    assert v.hear(b'quiet') is False and v.hear(b'wake') is True
    assert said == [REPLY]
    assert log == ["VOICE: heard 'marty' (0.91)", "VOICE: saying 'Hello.'"]

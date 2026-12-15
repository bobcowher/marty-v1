"""voice.ear / voice.serve: marty's ear (wake word on the webcam mic) and the voice service.
No vosk or mic here: the recognizer and the audio stream are fakes."""
import io
import json
import os
import threading
import time
import types

import pytest

from voice.ear import CHUNK, RATE, WAKE_WORDS, Ear, Mic, addressed, arecord
from voice.link import VoicePublisher
from voice.serve import published, serve


# ---- Ear --------------------------------------------------------------------------------------

class FakeVosk:
    """vosk as Ear uses it: one recognizer, fed chunks; `outcomes` is what each feed returns
    (None: utterance still going; else the JSON of a finished one)."""

    def __init__(self, outcomes):
        self.outcomes, self.built, self.fed = list(outcomes), {}, []
        self.final, self.resets = '{"text":""}', 0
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

            def FinalResult(self):
                return vosk.final

            def Reset(self):
                vosk.resets += 1
        self.KaldiRecognizer = KaldiRecognizer

    def Model(self, path):
        return path

    def SetLogLevel(self, level):
        pass


def said(*words):
    return json.dumps({'text': ' '.join(words), 'result': [{'word': w, 'conf': 1.0} for w in words]})


def test_ear_gives_the_words_of_each_finished_utterance():
    vosk = FakeVosk([None, said('[unk]'), '{"text":""}', said('hey', 'marty')])
    ear = Ear(['marty', 'hey'], model_dir='model', lib=vosk)
    assert [ear.feed(c) for c in (b'a', b'b', b'c', b'd')] == [[], ['[unk]'], [], ['hey', 'marty']]
    assert vosk.built == {'model': 'model', 'rate': RATE, 'grammar': ['marty', 'hey', '[unk]']}
    assert CHUNK == 3200   # 0.2 s of 16 kHz 16-bit mono


def test_a_recording_is_heard_to_its_end():
    # The last word has no pause after it: vosk only gives it up when asked for the final result
    vosk = FakeVosk([None, None])
    vosk.final = said('stop')
    assert Ear(['stop'], model_dir='m', lib=vosk).in_recording(b'x' * (CHUNK * 2)) == ['stop']


@pytest.mark.parametrize('words, meaning', [
    (['marty'], 'wake'), (['hey', 'marty'], 'wake'), (['marty', 'stop'], 'stop'), (['stop', 'marty'], 'stop'),
    (['marty', 'go', 'home'], 'home'), (['marty', 'please', 'stop'], 'stop'),
    (['stop'], None), (['go', 'home'], None),                 # not addressed to marty
    (['party'], None), (['[unk]', 'marty', '[unk]'], None),   # his name in someone's sentence
    (['marty', '[unk]', 'stop'], None), (['marty', 'go'], None), ([], None)])
def test_addressed_only_by_his_name_on_its_own_or_with_a_control_word(words, meaning):
    assert addressed(words) == meaning


def test_the_wake_grammar_offers_lookalikes():
    # With only "marty" to pick from, "party" and "mommy" were "marty": 41 of 110 (2026-12-15)
    assert {'marty', 'stop', 'home', 'party', 'mighty', 'mommy', 'smarty'} <= set(WAKE_WORDS)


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
    def __init__(self, heard):
        self.heard, self.fed, self.resets = heard, [], 0

    def feed(self, chunk):
        self.fed.append(chunk)
        return self.heard.get(chunk, [])

    def reset(self):
        self.resets += 1


class FakeMic:
    def __init__(self, *chunks):
        self.chunks, self.log = list(chunks), []

    def read(self):
        return self.chunks.pop(0) if self.chunks else b''

    def drain(self):
        self.log.append('drain')


class FakeCommander:
    def __init__(self, log):
        self.log = log

    def listen(self, mic, say):
        self.log.append('listen')

    def control(self, word, say):
        self.log.append(word)


EAR = {b'wake': ['marty'], b'stop': ['marty', 'stop'], b'talk': ['[unk]', 'marty', '[unk]']}


def run(*chunks, texts=()):
    mic, texts = FakeMic(*chunks), list(texts)
    ear, log = FakeEar(EAR), mic.log
    serve(ear, mic, lambda t: log.append(f'say {t}'), lambda: [texts.pop(0)] if texts else [],
          FakeCommander(log), chime=lambda: log.append('chime'), log=lambda line: None)
    return log, ear


def test_the_wake_word_gets_a_chime_that_is_drained_before_listening():
    log, ear = run(b'quiet', b'wake')
    assert log == ['chime', 'drain', 'listen', 'drain'] and ear.resets   # no "Hello.": the chime is the answer


def test_marty_stop_in_one_breath_stops_without_a_chime():
    log, _ = run(b'stop')
    assert log == ['stop', 'drain']


def test_talk_that_mentions_marty_gets_nothing():
    assert run(b'quiet', b'talk')[0] == []


def test_prompts_are_spoken_and_drained_from_the_mic():
    log, ear = run(b'quiet', b'quiet', texts=['Base joint home'])
    assert log == ['say Base joint home', 'drain'] and ear.resets == 1


def test_published_lists_what_main_py_sent_since_last_asked():
    pub = VoicePublisher(0)   # picks a free port
    due = published(pub.port)
    time.sleep(0.3)   # a SUB connects on its own time
    pub.say('Base joint home')
    pub.say('Elbow joint min limit')
    time.sleep(0.3)
    assert due() == ['Base joint home', 'Elbow joint min limit']
    assert due() == []

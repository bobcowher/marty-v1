"""A command, spoken after the wake word: heard, then carried out.

What robert says is the command, whatever it is: it is transcribed on marty (Whisper, on the
CPU) and sent as the run's text, exactly as the RUN tab sends typed text. Two words are
control words, "stop" and "home", and they are matched by the same list-only Vosk pass that
hears the wake word: single short words are where free transcription fails ("stop" came out
"so" in 2 of 4 voices; 2026-12-15).

The station on lab is the way to the policy server (marty can't reach that port) and to homing.
"""
import json
import urllib.error
import urllib.request

import numpy as np

CONTROL = ('stop', 'home')
STATION = 'http://lab.local:8090'
RATE = 16000
LOUD = 0.0126        # RMS above this is speech: about -38 dBFS (a quiet room is -46)
PAUSE_S = 1.0        # this much quiet ends the command
WAIT_S = 3.0         # this much quiet before anything is said: nothing to hear
MAX_S = 8.0


class Recorder:
    """Decides when the command is over: a pause after speech, a limit, or nothing said."""

    def __init__(self, rate=RATE, pause_s=PAUSE_S, wait_s=WAIT_S, max_s=MAX_S, loud=LOUD):
        self._rate, self._pause, self._wait, self._max, self._loud = rate, pause_s, wait_s, max_s, loud
        self.started = self.finished = False
        self.quiet = self.total = 0.0

    def done(self, chunk):
        """True once this chunk ended the command (or it had ended before)."""
        if self.finished:
            return True
        seconds = len(chunk) / 2 / self._rate
        x = np.frombuffer(chunk, dtype='<i2').astype(np.float32) / 32768
        speaking = float(np.sqrt((x ** 2).mean())) > self._loud
        self.total += seconds
        if not self.started:
            if speaking:
                self.started = True
            else:
                self.finished = self.total >= self._wait
        else:
            self.quiet = 0.0 if speaking else self.quiet + seconds
            self.finished = self.quiet >= self._pause or self.total >= self._max
        return self.finished

    def take(self, chunk):
        """The part of this chunk that belongs to the command."""
        return b'' if self.finished or not self.started else chunk


def understand(audio, transcribe, control):
    """{'kind': 'stop' | 'home' | 'run', 'text': ...} for a recording, or None if nothing made
    sense. `control` lists the control words heard in it; `transcribe` gives everything said."""
    if 'stop' in control:
        return {'kind': 'stop'}
    if 'home' in control:
        return {'kind': 'home'}
    text = transcribe(audio).strip().rstrip('.')
    return {'kind': 'run', 'text': text} if text else None


class Transcriber:
    """Whisper (faster-whisper, int8, on the CPU); loaded the first time it's needed."""

    def __init__(self, size='tiny'):
        self.size, self._model = size, None

    def __call__(self, audio):
        if self._model is None:
            from faster_whisper import WhisperModel
            self._model = WhisperModel(self.size, device='cpu', compute_type='int8')
        x = np.frombuffer(audio, dtype='<i2').astype(np.float32) / 32768
        segments, _ = self._model.transcribe(x, language='en', beam_size=1, condition_on_previous_text=False)
        return ' '.join(s.text.strip() for s in segments)


def station_post(base=STATION, timeout_s=5.0):
    """POST JSON to the station; {'ok': False, 'error': ...} when it can't be reached."""
    def post(path, body):
        request = urllib.request.Request(
            base + path, data=None if body is None else json.dumps(body).encode(),
            headers={'Content-Type': 'application/json'}, method='POST')
        try:
            with urllib.request.urlopen(request, timeout=timeout_s) as reply:
                return json.load(reply)
        except (OSError, ValueError) as e:   # URLError is an OSError
            return {'ok': False, 'error': f'lab not reachable ({e})'}
    return post


class Commander:
    def __init__(self, transcribe, control, post):
        self.transcribe, self.control, self.post = transcribe, control, post

    def __call__(self, mic, say):
        """Hear one command from the mic and carry it out."""
        recorder, audio = Recorder(), b''
        while chunk := mic.read():
            if recorder.done(chunk):
                break
            audio += recorder.take(chunk)
        command = understand(audio, self.transcribe, self.control(audio))
        print(f"VOICE: command {command}")
        if command is None:
            say("I didn't catch that.")
        elif command['kind'] == 'stop':
            self.post('/api/vla/stop', None)
            say('Stopping.')
        elif command['kind'] == 'home':
            self.post('/api/home', None)
            say('Going home.')
        else:
            say(command['text'])
            reply = self.post('/api/vla/run', {'text': command['text'], 'source': 'voice'})
            if not reply.get('ok'):
                say(f"I can't: {reply.get('error')}.")

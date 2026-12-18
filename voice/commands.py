"""A command, spoken after the wake word: heard, then carried out.

What you say is the command, whatever it is: it is transcribed on marty (Whisper, on the CPU)
and sent as the run's text, exactly as the RUN tab sends typed text. "Stop" and "home" on their
own are control words, also matched by a list-only Vosk pass: single short words are where free
transcription fails ("stop" came out "so" in 2 of 4 voices; 2026-12-15).

While a command runs marty only listens for those two, and says nothing to anything else.

The station on lab is the way to the policy server (marty can't reach that port) and to homing.
"""
import json
import re
import urllib.request

import numpy as np

from .ear import CONTROL, POLITE, WAKE

STATION = 'http://lab.local:8090'
RATE = 16000
LOUD = 0.0126        # RMS above this is speech: about -38 dBFS (a quiet room is -46)
PAUSE_S = 1.0        # this much quiet ends the command
WAIT_S = 3.0         # this much quiet before anything is said: nothing to hear
MAX_S = 8.0
LEAD_CHUNKS = 2      # kept from before the first loud chunk (0.4 s)


class Recorder:
    """Decides when the command is over: a pause after speech, a limit, or nothing said."""

    def __init__(self, rate=RATE, pause_s=PAUSE_S, wait_s=WAIT_S, max_s=MAX_S, loud=LOUD):
        self._rate, self._pause, self._wait, self._max, self._loud = rate, pause_s, wait_s, max_s, loud
        self.started = self.finished = False
        self.quiet = self.total = 0.0
        self._before = []    # the last quiet chunks before speech: words start quietly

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
        if self.finished:
            return b''
        if not self.started:
            self._before = [*self._before, chunk][-LEAD_CHUNKS:]
            return b''
        lead, self._before = b''.join(self._before), []
        return lead + chunk


def control_word(words):
    """'stop' or 'home' if that is all that was said, give or take politeness; else None."""
    rest = [w for w in words if w not in (*POLITE, 'moving', 'it', WAKE)]
    return rest[0] if rest and rest[0] in CONTROL and len(set(rest)) == 1 else None


def understand(audio, transcribe, words, running):
    """('stop' | 'home', None) or ('run', text) for a recording; None if nothing made sense.
    words: what the list-only pass heard in it. During a run any "stop" or "home" counts,
    however muddled the rest: stopping for nothing is cheaper than not stopping."""
    said = lambda: re.findall(r"[a-z0-9']+", text.lower())
    if running:
        heard = next((w for w in CONTROL if w in words), None)
        if heard is None:   # a second opinion, a second later
            text = transcribe(audio)
            heard = next((w for w in CONTROL if w in said()), None)
        return (heard, None) if heard else None
    heard = control_word(words)
    if heard:
        return heard, None
    text = transcribe(audio).strip().rstrip('.').strip()
    if not said():
        return None
    heard = control_word(said())
    return (heard, None) if heard else ('run', text)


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


def station_api(base=STATION, timeout_s=5.0):
    """ask(path) GETs, ask(path, body) POSTs JSON to the station; {'ok': False, 'error': ...}
    when it can't be reached or answers with an error of its own."""
    def ask(path, body=None):
        request = urllib.request.Request(
            base + path, data=None if body is None else json.dumps(body).encode(),
            headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(request, timeout=timeout_s) as reply:
                return json.load(reply)
        except (OSError, ValueError) as e:   # URLError is an OSError
            return {'ok': False, 'error': f'lab not reachable ({e})'}
    return ask


class Commander:
    def __init__(self, transcribe, words_in, lab):
        self.transcribe, self.words_in, self.lab = transcribe, words_in, lab

    def listen(self, mic, say):
        """Hear one command from the mic and carry it out."""
        running = self.lab('/api/vla/status').get('state') in ('running', 'homing')
        recorder, audio = Recorder(), b''
        while chunk := mic.read():
            if recorder.done(chunk):
                break
            audio += recorder.take(chunk)
        words = self.words_in(audio)
        command = understand(audio, self.transcribe, words, running)
        print(f"VOICE: command {command} (list: {' '.join(words) or '-'}; "
              f"{len(audio) / 2 / RATE:.1f} s{'; during a run' if running else ''})")
        if command is None:
            if not running:
                say("I didn't catch that.")
        elif command[0] == 'run':
            # Start first, then repeat it: the arm doesn't wait for marty to finish talking
            if self._ask('/api/vla/run', {'text': command[1], 'source': 'voice'}, say):
                say(command[1])
        else:
            self.control(command[0], say)

    def control(self, word, say):
        """Stop or go home: act first, then say so. Home ends the running command too."""
        if self._ask('/api/vla/stop', {}, say) and word == 'stop':
            say('Stopping.')
        if word == 'home' and self._ask('/api/home', {}, say):
            say('Going home.')

    def _ask(self, path, body, say):
        reply = self.lab(path, body)
        if not reply.get('ok'):
            say(f"I can't: {reply.get('error')}.")
        return bool(reply.get('ok'))

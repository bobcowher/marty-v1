"""Marty's voice service:  python -m voice.serve

Waits for the wake word on the webcam's mic and answers it; speaks what main.py publishes
(voice.link.VoicePublisher, on this machine). Owns the mic and the speaker, so it runs as
its own process beside main.py: rendering speech never touches the arm's loop.

The mic is read in a fifth-of-a-second rhythm by one thread; whatever marty says, it then
drains the mic of its own voice before listening again.

Needs vosk and its small English model:
    pip install vosk
    curl -sSL https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip   (unzip into
    ~/.local/share/vosk/; see ear.MODEL_DIR)
"""
import threading

import zmq

import voice
from .ear import Ear, WAKE, arecord
from .commands import CONTROL, STATION
from .link import PORT

REPLY = 'Hello.'


class Voice:
    """Hears the wake word and speaks; `say(text)` blocks until the sound is done."""

    def __init__(self, ear, say, reply=REPLY, log=print):
        self.ear, self._say, self.reply, self._log = ear, say, reply, log

    def hear(self, chunk):
        """Feed the mic; True if the wake word was heard (and answered)."""
        word = self.ear.feed(chunk)
        if word is None:
            return False
        self._log(f"VOICE: heard {word!r} ({self.ear.conf:.2f})")
        self.speak(self.reply)
        return True

    def speak(self, text):
        self._log(f"VOICE: saying {text!r}")
        self._say(text)


def published(port=PORT):
    """A callable listing what main.py has published since the last call."""
    socket = zmq.Context.instance().socket(zmq.SUB)
    socket.connect(f'tcp://127.0.0.1:{port}')
    socket.setsockopt_string(zmq.SUBSCRIBE, '')
    socket.LINGER = 0

    def due():
        out = []
        while socket.poll(0):
            out.append(socket.recv_json()['say'])
        return out
    return due


def serve(ear, mic, say, texts, reply=REPLY, warm=(), log=print, command=None):
    """Listen until the mic stops. `texts()` lists lines main.py published since last asked.
    command(mic, say), if given, takes the mic after each wake word (a chime, then a command);
    otherwise the wake word gets the reply."""
    v = Voice(ear, say, reply, log)

    def speak(text):
        v.speak(text)
        mic.drain()
    if warm:
        threading.Thread(target=lambda: [voice.render(t) for t in (*warm, reply)], daemon=True).start()
    while chunk := mic.read():
        for text in texts():
            speak(text)
        if v.hear(chunk):
            mic.drain()
            if command is not None:
                voice.chime()
                command(mic, v.speak)
                mic.drain()


def main(argv=None):
    import argparse

    from core.calibration import PHRASES
    from .commands import Commander, Transcriber, station_post
    p = argparse.ArgumentParser(description="marty's voice: wake word, commands, speech")
    p.add_argument('--station', default=STATION, help="the station (which reaches the policy server)")
    args = p.parse_args(argv)
    control = Ear(CONTROL)
    commander = Commander(Transcriber(), control.in_recording, station_post(args.station))
    print(f"VOICE: waiting for {WAKE!r}, then a command (stop, home, or anything to do); "
          f"speaking what main.py publishes")
    serve(Ear(), arecord(), voice.say, published(), warm=PHRASES, command=commander)


if __name__ == '__main__':
    main()

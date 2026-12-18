"""Marty's voice service:  python -m voice.serve

Waits for its name on the webcam's mic, chimes, and carries out what it's told next
(voice.commands); "marty, stop" and "marty, go home" also work in one breath. Speaks what
main.py publishes (voice.link.VoicePublisher, on this machine). Owns the mic and the speaker,
so it runs as its own process beside main.py: rendering speech never touches the arm's loop.

After any sound it makes, it drains the mic of it before listening again.

Needs vosk and its small English model:
    pip install vosk faster-whisper
    curl -sSL https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip   (unzip into
    ~/.local/share/vosk/; see ear.MODEL_DIR)
"""
import argparse
import threading

import zmq

import voice
from .commands import STATION, Commander, Transcriber, station_api
from .ear import CONTROL, POLITE, WAKE, Ear, addressed, arecord
from .link import PORT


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


def serve(ear, mic, say, texts, commander, chime=voice.chime, log=print):
    """Listen until the mic stops. texts() lists lines main.py published since last asked."""
    def speak(text):
        log(f"VOICE: saying {text!r}")
        say(text)

    def hush():   # what the mic picked up while marty made a sound isn't anyone talking to it
        mic.drain()
        ear.reset()

    while chunk := mic.read():
        for text in texts():
            speak(text)
            hush()
        words = ear.feed(chunk)
        asked = addressed(words)
        if asked is None:
            if WAKE in words:
                log(f"VOICE: ignored {' '.join(words)!r}")
            continue
        log(f"VOICE: heard {' '.join(words)!r}")
        if asked == 'wake':
            chime()
            hush()
            commander.listen(mic, speak)
        else:
            commander.control(asked, speak)
        hush()


def main(argv=None):
    from core.calibration import PHRASES
    p = argparse.ArgumentParser(description="marty's voice: its name, commands, speech")
    p.add_argument('--station', default=STATION, help="the station (which reaches the policy server)")
    args = p.parse_args(argv)
    commander = Commander(Transcriber(), Ear((*CONTROL, *POLITE, WAKE)).in_recording, station_api(args.station))
    threading.Thread(target=lambda: [voice.render(t) for t in PHRASES], daemon=True).start()
    print(f"VOICE: waiting for {WAKE!r}, then a command (stop, home, or anything to do); "
          f"speaking what main.py publishes")
    serve(Ear(), arecord(), voice.say, published(), commander)


if __name__ == '__main__':
    main()

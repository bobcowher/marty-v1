"""main.py publishes what marty should say; the voice service on the robot
(voice.serve) speaks it. Publishing is fire-and-forget, so the arm loop never waits."""
import zmq

PORT = 5556


class VoicePublisher:
    """Fire-and-forget: never blocks, and messages are dropped if no client is listening."""

    def __init__(self, port=PORT):
        self.socket = zmq.Context.instance().socket(zmq.PUB)
        self.socket.bind(f"tcp://*:{port}")

    def say(self, text):
        print(f"SAY: {text}")
        self.socket.send_json({'say': text})

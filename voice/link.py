"""main.py publishes what marty should say; the voice service on the robot
(voice.serve) speaks it. Publishing is fire-and-forget, so the arm loop never waits."""
import zmq

PORT = 5556


class VoicePublisher:
    """Fire-and-forget: never blocks, and messages are dropped if no client is listening."""

    def __init__(self, port=PORT):
        """Port 0 picks a free one; it's in .port (for tests)."""
        self.socket = zmq.Context.instance().socket(zmq.PUB)
        self.port = self.socket.bind_to_random_port('tcp://*') if not port else port
        if port:
            self.socket.bind(f"tcp://*:{port}")

    def say(self, text):
        print(f"SAY: {text}")
        self.socket.send_json({'say': text})

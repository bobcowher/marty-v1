"""Record from marty's webcam mic and print its level: peak and RMS in dBFS, per second.
    python tools/mic_check.py [seconds]

Quiet room is about -46 dBFS RMS on marty's C920. Run it with the arm moving to see how
loud the steppers are on the mic.
"""
import subprocess
import sys
import tempfile
import wave

import numpy as np

DEVICE = 'plughw:CARD=C920'
RATE = 16000
def db(value):
    return 20 * np.log10(max(float(value), 1e-9))


def record(seconds, device=DEVICE):
    """The recording as float samples in [-1, 1]."""
    with tempfile.NamedTemporaryFile(suffix='.wav') as f:
        subprocess.run(['arecord', '-q', '-D', device, '-r', str(RATE), '-f', 'S16_LE', '-c', '1',
                        '-d', str(seconds), f.name], check=True)
        with wave.open(f.name) as w:
            return np.frombuffer(w.readframes(w.getnframes()), dtype='<i2').astype(np.float32) / 32768


def main():
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    x = record(seconds)
    rms = db(np.sqrt((x ** 2).mean()))
    print(f"{len(x) / RATE:.1f} s: peak {db(np.abs(x).max()):.1f} dBFS, rms {rms:.1f} dBFS")
    for i in range(0, len(x) - RATE + 1, RATE):
        s = x[i:i + RATE]
        print(f"  s{i // RATE}: peak {db(np.abs(s).max()):.1f}  rms {db(np.sqrt((s ** 2).mean())):.1f}")


if __name__ == '__main__':
    main()

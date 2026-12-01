"""Make a clean TTS voice sound like a small robot (Wall-E-ish). Pure numpy."""
import numpy as np

# Pitch is raised by synthesizing slower (tts length_scale * PITCH) and then
# playing faster by the same factor, so duration is unchanged but pitch and
# formants both rise - a smaller "throat", which is most of the character.
PITCH = 1.13

WARBLE_HZ = 6.2        # vibrato rate
WARBLE_DEPTH = 0.025   # fraction of pitch
GRIT_BITS = 6          # bit depth of the crushed copy
GRIT_MIX = 0.25        # how much crushed signal is blended in
RING_HZ = 36.0         # ring modulator, adds a metallic buzz
RING_MIX = 0.32
BAND = (250.0, 5000.0)  # small-speaker band-pass, Hz


def resample(audio, factor):
    """Play `factor` times faster (shorter, higher)."""
    n = int(len(audio) / factor)
    return np.interp(np.arange(n) * factor, np.arange(len(audio)), audio)


def warble(audio, rate):
    """Vibrato: read through the audio at a speed that wobbles around 1."""
    t = np.arange(len(audio)) / rate
    speed = 1.0 + WARBLE_DEPTH * np.sin(2 * np.pi * WARBLE_HZ * t)
    pos = np.clip(np.cumsum(speed) - speed[0], 0, len(audio) - 1)
    return np.interp(pos, np.arange(len(audio)), audio)


def grit(audio):
    levels = 2 ** (GRIT_BITS - 1)
    crushed = np.round(audio * levels) / levels
    return (1 - GRIT_MIX) * audio + GRIT_MIX * crushed


def ring(audio, rate):
    t = np.arange(len(audio)) / rate
    return (1 - RING_MIX) * audio + RING_MIX * audio * np.sin(2 * np.pi * RING_HZ * t)


def band_pass(audio, rate):
    spectrum = np.fft.rfft(audio)
    freqs = np.fft.rfftfreq(len(audio), 1 / rate)
    spectrum[(freqs < BAND[0]) | (freqs > BAND[1])] = 0
    return np.fft.irfft(spectrum, len(audio))


def walle(audio, rate):
    """`audio` should be synthesized PITCH times slower than normal speech."""
    out = resample(audio, PITCH)
    out = warble(out, rate)
    out = ring(out, rate)
    out = grit(out)
    out = band_pass(out, rate)
    peak = np.max(np.abs(out))
    return (0.9 * out / peak if peak > 0 else out).astype(np.float32)

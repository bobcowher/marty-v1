import re
from pathlib import Path

FIRMWARE = Path(__file__).resolve().parent.parent / 'firmware' / 'firmware.ino'


def test_time_checks_survive_the_clock_wrapping():
    # micros() wraps every 71.6 min. `now >= next_time` then stays false until the
    # clock climbs back past next_time, up to another 71 min with the motors
    # holding but never stepping (2026-12-01: "joystick falls offline if I stop
    # using it"). Compare times by subtracting: (long)(now - next_time) >= 0.
    code = re.sub(r'//.*', '', FIRMWARE.read_text())
    unsafe = re.findall(r'\b\w*(?:now|time)\w*\s*(?:>=|<=|>|<)\s*[\w.]*(?:time|now)\w*\b', code)
    assert unsafe == []


def test_encoders_are_read_every_pass_not_only_if_found_at_boot():
    # A sensor plugged in or re-seated after power-on must come back without a reset
    code = re.sub(r'//.*', '', FIRMWARE.read_text())
    assert 'if (encoder_found[next_encoder])' not in code
    for c in ('-1', '-2', '-3', '-4'):
        assert f'return {c};' in code, f"readEncoder should return {c}"

"""Refuse a firmware flash unless the arm is at home.

Flashing resets the Mega, which drops the stepper drivers: anything held up
by motor torque falls. Run with marty.service stopped (it holds the port).
Only reads the Mega's STATE lines; sends nothing.

Exit 0 = at home, safe to flash. Exit 1 = not safe (reason printed).
"""
import math
import subprocess
import sys
import time

import serial

from robot import Arm

FLASH_TOLERANCE_DEG = 2.0  # homing stops within 1 deg; leave room for encoder jitter
READ_TIMEOUT_S = 2.0       # STATE arrives every 100 ms


def home_problems(calibration, encoders, tolerance=FLASH_TOLERANCE_DEG):
    """Reasons the arm is not safely at home; empty means safe."""
    homed = {j: cal for j, cal in calibration.items() if 'home' in cal}
    if not homed:
        return ["no home saved in calibration.json"]
    if encoders is None:
        return ["no STATE line with encoder readings from the Mega"]
    problems = []
    for j, cal in sorted(homed.items()):
        if encoders[j] < 0:
            problems.append(f"joint {j}: no encoder reading")
            continue
        err = Arm.raw_to_deg(j, encoders[j], cal['zero_raw']) - cal['home']
        if math.isnan(err) or abs(err) > tolerance:
            problems.append(f"joint {j}: {err:+.1f} deg from home")
    return problems


def parse_encoders(line):
    """Encoder readings from a STATE line, or None."""
    parts = line.split()
    if len(parts) >= 12 and parts[0] == "STATE":
        try:
            return [int(p) for p in parts[7:12]]
        except ValueError:
            return None
    return None


def read_encoders(port):
    """Latest encoder readings from the Mega, or None if none arrive in time."""
    # Keep DTR up on open/close, or opening the port resets the Mega.
    subprocess.run(['stty', '-F', port, '-hupcl'], capture_output=True)
    with serial.Serial(port, 115200, timeout=0.2) as ser:
        ser.reset_input_buffer()  # may hold a partial line
        deadline = time.monotonic() + READ_TIMEOUT_S
        while time.monotonic() < deadline:
            encoders = parse_encoders(ser.readline().decode(errors='replace'))
            if encoders is not None:
                return encoders
    return None


def main():
    port = Arm.get_arduino_port()
    if port is None:
        print("check_home: no Arduino found")
        return 1
    problems = home_problems(Arm.load_calibration(), read_encoders(port))
    if problems:
        print("check_home: NOT at home, refusing to flash:")
        for p in problems:
            print(f"  {p}")
        print("Press Back to go home, then deploy again (or pass --force).")
        return 1
    print("check_home: arm at home, OK to flash")
    return 0


if __name__ == "__main__":
    sys.exit(main())

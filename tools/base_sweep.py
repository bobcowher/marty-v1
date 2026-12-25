"""Measure the base encoder's table: raw reading -> true degrees, with motor steps as the ruler.

The base's encoder is off-centre, so its degrees aren't all the same size. Home the arm and
clear the space around it, then stop the marty service first (it holds the serial port):
    systemctl --user stop marty && python -m tools.base_sweep; systemctl --user start marty

The base's soft limits are OFF in here. It moves only when you type a move; Ctrl-C stops it.
    20        turn 20 degrees left (-20: right), roughly
    left      the arm is square at a real 90 left. Arrive turning right, to take up backlash:
              go a little past, then come back.
    right     the arm is square at a real 90 right. Get here from left by right turns only.
    save      write the table to calibration.json
    q         quit
"""
import contextlib
import io
import time

from core.robot import ACTION_SIGN, ENCODER_COUNTS, Arm, _table_deg

BASE = 0
STEPS_PER_DEG = 130.2  # measured with this tool, 2026-12-25; only sizes the moves, not the table
HOP_DEG = 5            # stop this often to read the encoder at rest
MAX_FROM_START_DEG = 115
SPEED = 0.2            # normalized action, ~600 steps/s
SETTLE_S = 0.4         # every encoder is re-read each 100 ms


def build_table(samples, left, right):
    """[[raw, degrees], ...] from (steps, raw) samples and the step counts at 90 left and right.

    Raw counts on past 0 and 4095 instead of wrapping. ValueError if the sweep can't be right."""
    if left >= right:  # positive steps turn right
        raise ValueError("left and right are swapped")
    bins = {}
    previous = None
    for steps, raw in sorted(samples):
        if previous is not None:  # unwrap: the nearest turn to the last reading
            raw += ENCODER_COUNTS * round((previous - raw) / ENCODER_COUNTS)
        previous = raw
        deg = 90 - 180 * (steps - left) / (right - left)
        bins.setdefault(round(deg), []).append((raw, deg))
    table = [[round(sum(r for r, _ in b) / len(b), 1), round(sum(d for _, d in b) / len(b), 2)]
             for _, b in sorted(bins.items())]
    if len(table) < 2 or any(b[0] <= a[0] for a, b in zip(table, table[1:])):
        raise ValueError("the encoder did not follow the motor all the way - stalled, or not enough samples")
    return table


def quietly(call, *args):
    """Arm.step prints every command; keep that off the prompt."""
    with contextlib.redirect_stdout(io.StringIO()):
        return call(*args)


def settle(arm):
    end = time.monotonic() + SETTLE_S
    while time.monotonic() < end:
        arm.get_position()
        time.sleep(0.02)
    if arm.encoders[BASE] < 0:
        raise RuntimeError("no reading from the base encoder")
    return arm.position[BASE], arm.encoders[BASE]


def hop(arm, deg):
    """Turn about deg degrees (positive = left), stop, and return the (steps, raw) there."""
    start, goal = arm.position[BASE], abs(deg) * STEPS_PER_DEG
    action = [0.0] * 6
    action[BASE] = ACTION_SIGN[BASE] * (SPEED if deg > 0 else -SPEED)
    deadline = time.monotonic() + 2 + goal / 200
    try:
        while abs(arm.position[BASE] - start) < goal:
            if time.monotonic() > deadline:
                raise RuntimeError("the base's step count isn't moving")
            quietly(arm.step, action)
            time.sleep(0.04)  # inside the firmware's 150 ms watchdog
    finally:
        arm.stop()
    return settle(arm)


def move(arm, deg, start, samples):
    """Turn deg degrees in hops, adding a sample at each stop."""
    side = 1 if deg > 0 else -1
    left_to_go = abs(deg)
    while left_to_go > 0:
        size = side * min(HOP_DEG, left_to_go)
        now = -(arm.position[BASE] - start) / STEPS_PER_DEG
        if abs(now + size) > MAX_FROM_START_DEG and abs(now + size) > abs(now):
            print(f"Stopped: that is more than {MAX_FROM_START_DEG} degrees from the start")
            return
        samples.append(hop(arm, size))
        left_to_go -= abs(size)


def main():
    arm = Arm()
    time.sleep(2)  # opening the port can reset the Mega; let it boot
    arm.unlimited_joint = BASE
    start, raw = settle(arm)
    zero = arm.calibration[BASE]['zero_raw']
    samples, left, right = [], None, None
    print(__doc__)
    while True:
        try:
            text = input(f"[steps {arm.position[BASE] - start:+d}, raw {arm.encoders[BASE]}] > ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            break
        try:
            if text == 'q':
                break
            elif text == 'left':
                here = settle(arm)
                left, right, samples = here[0], None, [here]
                print("Left marked. Now right turns only, to 90 on the other side.")
            elif text == 'right':
                here = settle(arm)
                right = here[0]
                samples.append(here)
                print("Right marked.")
            elif text == 'save':
                if left is None or right is None:
                    print("Mark left, then right, first")
                    continue
                table = build_table(samples, left, right)
                at_zero = _table_deg(table, zero)
                print(f"{len(table)} points, {(right - left) / 180:.1f} steps per degree. "
                      f"The saved zero sits at {at_zero:+.1f} degrees between your marks (0 is ideal).")
                if input("Write it to calibration.json? [y/N] ").strip().lower() == 'y':
                    arm.save_calibration({BASE: {'zero_raw': zero, 'table': table}})
                    print("Saved.")
            elif text:
                move(arm, float(text), start, samples)
        except KeyboardInterrupt:
            print("\nStopped")
        except (ValueError, RuntimeError) as e:
            print(e)
    arm.stop()


if __name__ == '__main__':
    main()

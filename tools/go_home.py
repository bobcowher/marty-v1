"""Drive the arm home without the controller (what Back does), e.g. before a flash.

    systemctl --user stop marty && python -m tools.go_home [--go]; systemctl --user start marty

Without --go it only reports how far each joint is from home. With --go it
homes using Arm.home_action() at 50 Hz, soft limits on, and aborts if a joint
moves away from home (a wrong ACTION_SIGN) or homing takes too long.
"""
import math
import sys
import time

from core.robot import Arm

DIVERGE_DEG = 3.0   # abort if a joint gets this much farther from home than its best
TIMEOUT_S = 60.0


def errors(arm):
    pos = arm.joint_pos()
    return {j: cal['home'] - pos[j] for j, cal in arm.calibration.items() if 'home' in cal}


def main():
    arm = Arm()
    time.sleep(0.3)  # let a STATE line arrive
    err = errors(arm)
    for j, e in sorted(err.items()):
        print(f"joint {j}: {e:+.1f} deg to home")
    if '--go' not in sys.argv:
        return 0
    if any(math.isnan(e) for e in err.values()):
        print("missing encoder reading - not homing")
        return 1

    best = {j: abs(e) for j, e in err.items()}
    deadline = time.monotonic() + TIMEOUT_S
    try:
        while (action := arm.home_action()) is not None:
            for j, e in errors(arm).items():
                best[j] = min(best[j], abs(e))
                if abs(e) > best[j] + DIVERGE_DEG:
                    print(f"joint {j} moving away from home ({e:+.1f} deg) - aborting")
                    return 1
            if time.monotonic() > deadline:
                print("homing timed out - aborting")
                return 1
            arm.step(action)
            time.sleep(0.02)
    finally:
        arm.stop()
    if arm.home_error:
        print(f"NOT home: {arm.home_error}")
        return 1
    print("home: " + ", ".join(f"joint {j} {e:+.1f}" for j, e in sorted(errors(arm).items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())

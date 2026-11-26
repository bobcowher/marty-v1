# Gripper: XR3230 bus servo, hold-to-move

## Intent
Make the XR3230 gripper a first-class part of Marty: `Arm` drives it, the
Logitech pad opens and closes it, and the gym/server path carries it with no
special case. The gripper itself isn't designed yet, so this is the control
stack it will be built around.

## Goals
- Hold a button to close at a steady rate, hold the other to open; release
  holds position.
- `action[5]` is a rate command (-1, 0, +1), same as the wrist tilt.
- `position[5]` reports the servo's real position (ticks, 0-4095), not a fake 90.
- Arm still works if the servo board is unplugged (warn, gripper = no-op).

## Non-goals
- Force sensing / adaptive grip. Load and current registers exist, but are
  untested under resistance. Revisit after a torque test.
- Gripper steps in the Start-button calibration sequence.
- Daisy-chaining (servo stays at ID 1).

## Anti-goals
- Crushing things or stalling hot: a torque cap is always on.
- Breaking the existing joints or the Mega port pick (the CH340 servo board
  must never be mistaken for the Mega).

## Constraints (measured 2026-11-26)
- Feetech STS register map, 1 Mbaud, ID 1, on a CH340 at `/dev/ttyUSB0`.
- Needs 12V on the board's barrel jack; on USB 5V alone it can't move.
- Registers: torque enable 40, accel 41, goal pos 42, goal speed 46, torque
  limit 48, present pos 56.

## Approaches
- **A. Hold to move (chosen).** Rate command in `action[5]`; each step nudges
  the goal by a fixed tick count, clamped to open/closed limits. Matches the
  other five joints, so server/env/RL need nothing new.
- **B. Absolute target in the action.** Same grip for the same action, good for
  demos, but the only absolute dim in a velocity action space. Easy to move to
  later; change is confined to `controller.py` and `action[5]`.
- **Analog trigger → grip.** Ruled out: Dual Action L2/R2 are digital.

## Design
- **`gripper.py`, `Gripper` class.** Minimal STS driver (packet build, read,
  write; no new dependency). Finds its port as a CH340 that isn't the Mega's
  port, and confirms by ping. On init: torque limit, goal speed, accel set;
  goal = current position; torque on.
  - `step(direction)`: goal += direction × `TICKS_PER_STEP`, clamped to
    [`OPEN_TICKS`, `CLOSED_TICKS`]; writes goal only when it changes.
  - `position()`: reads present position.
- **`Arm`** creates a `Gripper` (or None if not found), calls
  `gripper.step(action[5])` in `step()`, and puts `gripper.position()` in
  `position[5]`. `stop()` leaves the gripper holding (dropping torque would
  drop whatever it's holding).
- **`controller.py`**: L2 / R2 → `action[5]`.
- **Firmware: unchanged.** The MOVE string keeps its 6th field, sent as 0, so
  no reflash is needed; the dead PWM servo code can go in a later cleanup.

## Calls I made (Robert to check)
- **Buttons: R2 closes, L2 opens.** Index fingers, next to the wrist on L1/R1.
  Button numbers (6/7 vs 7/8: memory and code disagree) measured on the pad
  before wiring.
- **Torque cap 30%** (300 of 1000) to start: it moved cleanly at 30% in testing.
- **Rate: 10 ticks per step**, ≈ 44°/s at the 50 Hz loop. Bench test: too slow;
  now 30 ticks/step (≈130°/s), and closing runs toward lower ticks.
- **Limits are constants in `gripper.py`**, defaulting to a wide range until the
  gripper exists; set real open/closed values once it's built.
- **Firmware left alone** this round (changed from my earlier "remove it": not
  worth a reflash for dead code).

## Left to the builder
- Unit tests for packet checksum, clamping, and no-write-when-unchanged against
  a fake serial port.

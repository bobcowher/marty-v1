# Gripper auto-homing

## Intent
The gripper finds its own open and closed limits by driving gently into each
hard stop and watching for the stall, instead of someone jogging it and typing
numbers in. The limits are a safety boundary: no action (pad, agent, bug) may
drive the gripper past them.

## Goals
- Homing runs when invoked: Start (calibration) homes the gripper first, then
  walks the joints as today. Nothing runs it automatically. Back ("go home")
  is unchanged.
- Limits enforced at every level: actions are only a direction (-1/0/+1);
  `Gripper` clamps its position goal; the servo's own angle-limit registers
  refuse anything outside.
- No homed limits → the gripper doesn't move.

## Non-goals
- Telling binding from an end stop automatically (no expected stroke yet; the
  design keeps changing). Homing prints the stroke; Robert judges.
- Force/adaptive grip.

## Approaches
- **Chosen: `Gripper.home()`, called at the start of calibration
  (`Calibration._start`, the Start button).** Calibration is already where
  limits get captured. One method, reachable later by an agent command.
- Standalone `home_gripper.py`: dropped; the Start flow already exists.
- On Back (go home): wrong button — Back moves to saved poses, it doesn't
  find limits.
- Home at boot: ruled out — moves unprompted, drops what it holds.

## Design
- **Start press** (calibration not active): `robot.stop()`, then
  `robot.home_gripper()` (blocks a few seconds; joints are stopped), then the
  joint walk-through as today. Runs even when no joint has an encoder
  reading. Failure is said and printed, and the joint walk-through continues.
- **Saving:** gripper limits are saved as soon as homing succeeds, not with
  the joints at the end. They're measured, not hand-captured, and the gripper
  is already running on them; a Back-cancel of the joint walk-through doesn't
  discard them (otherwise a restart would silently revert to the old ones).
- **Voice:** new phrases (gripper homing, homing failed) go in `PHRASES` so
  the voice can render them ahead of time.
- **`Gripper.home()`**: wheel mode, ~15% torque, ~300 ticks/s. Toward open
  until stall, then toward closed until stall, positions unwrapped across the
  seam. Stall = speed near 0 for a short window after moving. Then position
  mode, ending at the open limit.
- **Fails loudly and locks the gripper** if: no stall within one turn
  (gearing disconnected); the two stops straddle the 0/4095 seam; the stroke
  is implausibly short; the servo stops answering. Locked = no limits in
  memory and the saved limits file deleted, so a restart stays locked. Only a
  successful homing unlocks it. (Robert: "I'd rather fail loudly.")
- **Saved limits** sit 50 ticks (~4°) inside each stop. Stored in
  `gripper.json` beside `calibration.json` (that file's loader int()s every
  key, so a `gripper` key would crash it), and written to the servo's
  min/max angle-limit registers (EEPROM; verify the write on this servo).
- **Normal running**: position mode hold-to-move as before (`WHEEL_MODE`
  goes away), clamped to the homed limits; 30% cap and lead cap unchanged.

## Calls I made (Robert to check)
- Homing torque 15%, speed 300 ticks/s, 50-tick margin.
- Open stop first, then closed; ends open.
- `gripper.json` for storage, git-ignored like `calibration.json`.
- Gripper limits save on homing success, independent of the joint cancel.

## Left to the builder
- Stall thresholds from bench data (Friday: speed fell to 0 with load at the cap).
- Where the open/closed direction convention lives (currently CLOSED < OPEN).

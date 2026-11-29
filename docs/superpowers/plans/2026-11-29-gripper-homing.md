# Gripper Homing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Start (calibration) homes the gripper by stalling gently into each hard stop, saves the limits, and the gripper refuses to move without them.

**Architecture:** `Gripper.home()` searches in wheel mode, then returns the servo to position mode with the limits clamped in software and written to the servo's own angle-limit registers. Limits live in `gripper.json`; no file means locked. `Calibration._start` calls `Arm.home_gripper()` before the joint walk-through.

**Tech Stack:** Python, pyserial, pytest. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-11-29-gripper-homing-design.md`

## Global Constraints

- Actions stay directional: `action[5]` is -1 (open), 0, +1 (close). Nothing outside `gripper.py` sees ticks or modes.
- Normal running is position mode. Wheel mode exists only inside `home()`. `WHEEL_MODE`, `WHEEL_SPEED`, `WHEEL_TIMEOUT` and `_spin` are removed.
- Closing runs toward lower ticks: `CLOSE_SIGN = -1` replaces `OPEN_TICKS`/`CLOSED_TICKS`.
- Homing: torque 150 (15%), speed 300 ticks/s, margin 50 ticks inside each stop, min stroke 200 ticks, one turn (4096 ticks) max search per direction.
- No limits → `step()` does nothing. A failed homing deletes `gripper.json` and locks; only a successful homing unlocks.
- `gripper.json` sits beside `calibration.json` and is git-ignored. `calibration.json` is untouched (its loader `int()`s every key).
- Normal-running torque cap 300 and lead cap unchanged.
- Tests: `~/anaconda3/envs/marty-v1/bin/python -m pytest -q tests`. Commits: no `Co-Authored-By` trailer.

## Review Focus

1. **Homing with the gearing disconnected** (free spin): fails after one turn, locks; doesn't spin forever. Test in Task 3.
2. **Servo goes silent mid-homing:** fails and locks within the time bound; never hangs the loop. Test in Task 3.
3. **Restart after a failed homing:** stays locked (file gone). Test in Task 3.
4. **Start with no gripper plugged in:** joint calibration runs exactly as today, no gripper phrases. Test in Task 4.
5. **Start with a gripper but no joint encoders:** the gripper still homes; calibration then says nothing to calibrate. Test in Task 4.

---

### Task 1: Bench check of the servo's angle-limit registers

No code in the repo. Write a scratch script (in the session scratchpad, run on marty with the service stopped) that:
1. Reads min/max angle limit (regs 9-10, 11-12) and lock (55). Expected: 0, 4095.
2. Unlocks (55 = 0), writes min = pos-200, max = pos+200, relocks (55 = 1); reads them back.
3. Position mode, goal = pos-400 at 30% torque. Expected: stops near pos-200.
4. Wheel mode, closing at 300 ticks/s for 1.5 s. Record whether it passes pos-200.
5. Restores limits to 0/4095, position mode, holds.

- [ ] **Step 1:** Tell Robert it will move ~35° toward closed, then run it. Record results in the ledger.
- [ ] **Step 2: Rulings from results.**
  - Limits read back and enforce in position mode → Task 3 writes them.
  - They don't → Task 3 skips the register write (software clamp only), ledgered.
  - Wheel mode blocked by them → `home()` widens to 0/4095 before searching (Task 3 does this regardless).

---

### Task 2: Limits file, lock, position mode only

**Files:**
- Modify: `gripper.py`, `.gitignore` (add `gripper.json`)
- Test: `tests/test_gripper.py`

**Interfaces:**
- Produces:
  - `LIMITS_FILE` (path beside `calibration.json`), `CLOSE_SIGN = -1`
  - `load_limits(path) -> tuple[int, int] | None` — `(open_ticks, closed_ticks)` from `{"open": int, "closed": int}`; None if missing or unreadable.
  - `save_limits(path, open_ticks, closed_ticks) -> None`; `clear_limits(path) -> None` (no error if missing).
  - `Gripper(ser, limits_file=LIMITS_FILE)`; attribute `limits: tuple[int, int] | None`. Locked at start prints `Gripper locked: no homed limits - press Start to home it`.
  - `step(direction)`: locked → no write, prints the locked line once per lock. Else as today, with `sign = CLOSE_SIGN * direction` and the clamp between `min(limits)` and `max(limits)`.

- [ ] **Step 1: Update the tests.** The autouse fixture pins `CLOSE_SIGN = 1`, `TICKS_PER_STEP = 10`, `MAX_LEAD_TICKS = 100` and writes a limits file `{open: 0, closed: 4095}` in `tmp_path`. Every `Gripper(...)` in the tests passes `limits_file=`. So existing step tests keep their numbers. Delete `test_limits_in_either_order` and the five wheel-mode tests. Change the clamp test to use a limits file with `closed: 255`. Add:

```python
def test_without_limits_the_gripper_is_locked(tmp_path):
    fake = FakeServo(position=250)
    g = gripper.Gripper(fake, limits_file=str(tmp_path / 'none.json'))
    assert g.limits is None
    fake.writes.clear()
    g.step(1); g.step(-1)
    assert fake.writes == []

def test_limits_round_trip(tmp_path):
    p = str(tmp_path / 'g.json')
    gripper.save_limits(p, 3750, 1050)
    assert gripper.load_limits(p) == (3750, 1050)
    gripper.clear_limits(p); gripper.clear_limits(p)
    assert gripper.load_limits(p) is None
```

- [ ] **Step 2:** Run. Expected: FAIL (`limits_file` unexpected keyword).
- [ ] **Step 3:** Implement per Interfaces. `_setup` always writes mode 0 and the position goal.
- [ ] **Step 4:** Full suite passes.
- [ ] **Step 5: Commit** — `gripper: limits come from gripper.json; no limits, no movement; position mode only`

---

### Task 3: `Gripper.home()`

**Files:**
- Modify: `gripper.py`
- Test: `tests/test_gripper_homing.py`

**Interfaces:**
- Consumes: Task 2's `save_limits`, `clear_limits`, `limits`, `CLOSE_SIGN`.
- Produces: `Gripper.home(clock=time.monotonic, sleep=time.sleep) -> bool`. Constants `HOME_TORQUE = 150`, `HOME_SPEED = 300`, `HOME_MARGIN = 50`, `MIN_STROKE = 200`, `STALL_SPEED = 20`, `STALL_TIME = 0.15`. It reads position and speed together (regs 56-59, speed sign bit 15).

Behavior:
1. Widen the servo angle limits to 0/4095 (unlock 55, write 9 and 11, relock). Torque off, mode 1, torque 150, torque on.
2. Each leg, open first (`-CLOSE_SIGN`) then closed: spin at 300 ticks/s, polling every 20ms. Track unwrapped position (a jump of more than 2048 between polls is a wrap). Stall = |speed| < 20 for 0.15 s, starting 0.3 s into the leg. A leg fails if `4096 / 300 + 1` seconds pass first, or if 0.5 s goes by with no reply.
3. Stop the spin. Fail if the two unwrapped stops sit in different 4096-blocks (straddling the seam), or if the stroke is under 200.
4. Success: both limits move 50 ticks inward from their stops: `open_ticks = open_raw + CLOSE_SIGN * HOME_MARGIN`, `closed_ticks = closed_raw - CLOSE_SIGN * HOME_MARGIN` (raw = the stop's position mod 4096). Write servo angle limits (min, max of the two) per the Task 1 ruling. Run `_setup` in position mode at the current position, then goal = `open_ticks`, `save_limits`, set `self.limits`, print stops and stroke in degrees, return True.
5. Failure: print the reason, `self.limits = None`, `clear_limits`, `_setup` at the current position (position mode, holding), return False.

Test double `SimServo` (in the test file), sharing a fake clock with `sleep`. It keeps an unwrapped position and, on each read, moves it by the wheel speed × elapsed time, clamped to `stops=(lo, hi)` (None = no stops). While clamped it reports speed 0, otherwise the commanded speed. It reports position mod 4096, records WRITEs as `(addr, value)`, and answers mode-0 position reads like `FakeServo`. A `silent_after` time makes it stop answering.

- [ ] **Step 1: Write the failing tests** (all with `CLOSE_SIGN = -1`):

```python
def test_home_finds_both_stops_and_saves_limits(tmp_path):
    g, sim, path = homed(tmp_path, start=3700, stops=(1000, 3800))
    assert g.home(sim.clock, sim.sleep) is True
    assert g.limits == (3750, 1050)
    assert gripper.load_limits(path) == (3750, 1050)
    assert sim.mode == 0 and sim.goal == 3750

def test_home_writes_servo_angle_limits(tmp_path):   # drop if Task 1 ruled no
    g, sim, path = homed(tmp_path, start=3700, stops=(1000, 3800))
    g.home(sim.clock, sim.sleep)
    w = sim.writes
    assert w.index((55, 0)) < w.index((9, 1050)) < w.index((55, 1), w.index((9, 1050)))
    assert (11, 3750) in w

def test_home_without_a_stop_fails_and_stays_locked_after_restart(tmp_path):
    g, sim, path = homed(tmp_path, start=3700, stops=None, saved=(3750, 1050))
    assert g.home(sim.clock, sim.sleep) is False
    assert g.limits is None and gripper.load_limits(path) is None
    assert sim.clock() < 100 + 2 * (4096 / 300 + 2)   # bounded, didn't spin forever
    restarted = gripper.Gripper(sim, limits_file=path)
    assert restarted.limits is None

def test_home_fails_when_stops_straddle_the_seam(tmp_path):
    g, sim, path = homed(tmp_path, start=200, stops=(-300, 2500))
    assert g.home(sim.clock, sim.sleep) is False and g.limits is None

def test_home_fails_on_a_short_stroke(tmp_path):
    g, sim, path = homed(tmp_path, start=3700, stops=(3600, 3750))
    assert g.home(sim.clock, sim.sleep) is False

def test_home_fails_when_the_servo_goes_silent(tmp_path):
    g, sim, path = homed(tmp_path, start=3700, stops=(1000, 3800), silent_after=1.0)
    assert g.home(sim.clock, sim.sleep) is False
    assert g.limits is None
```

`homed(tmp_path, start, stops, saved=None, silent_after=None)` builds the `SimServo`, writes `saved` to the limits file if given, and returns `(Gripper(sim, limits_file=path), sim, path)`.

- [ ] **Step 2:** Run. Expected: FAIL (`no attribute 'home'`).
- [ ] **Step 3:** Implement per the behavior above.
- [ ] **Step 4:** Full suite passes.
- [ ] **Step 5: Commit** — `gripper: home() finds both stops by stall, saves limits, locks on any failure`

---

### Task 4: Start runs gripper homing

**Files:**
- Modify: `robot.py` (`home_gripper`), `calibration.py` (`_start`, phrases, `PHRASES`)
- Modify: `tests/test_calibration.py` (`make_arm` sets `arm.home_gripper = lambda: None`)
- Test: `tests/test_calibration_sequence.py`

**Interfaces:**
- Consumes: `Gripper.home() -> bool`.
- Produces: `Arm.home_gripper() -> bool | None` — `stop()`, then `gripper.home()`; None with no gripper. Phrases `GRIPPER_HOMING = "Homing gripper"`, `GRIPPER_HOMED = "Gripper homed"`, `GRIPPER_FAILED = "Gripper homing failed. Gripper locked"`, appended to `PHRASES`.

`_start`: if `arm.gripper` is not None, say HOMING, call `arm.home_gripper()`, say HOMED or FAILED. Then the joint logic, unchanged.

- [ ] **Step 1: Write the failing tests**

```python
def test_start_homes_the_gripper_before_the_joints(arm):
    arm.gripper = object(); arm.home_gripper = lambda: True
    said = []; Calibration(arm, say=said.append).press()
    assert said[:4] == [GRIPPER_HOMING, GRIPPER_HOMED, STARTED, "Shoulder joint, vertical"]

def test_failed_gripper_homing_is_said_and_joints_continue(arm):
    arm.gripper = object(); arm.home_gripper = lambda: False
    said = []; cal = Calibration(arm, say=said.append); cal.press()
    assert GRIPPER_FAILED in said and cal.active

def test_gripper_homes_even_with_no_joint_encoders(arm):
    arm.encoders = [-1] * 5
    calls = []; arm.gripper = object(); arm.home_gripper = lambda: calls.append(1) or True
    Calibration(arm, say=lambda s: None).press()
    assert calls == [1]

def test_without_a_gripper_calibration_says_nothing_new(arm):
    said = []; Calibration(arm, say=said.append).press()
    assert said == [STARTED, "Shoulder joint, vertical"]

def test_phrases_include_gripper_lines():
    assert {GRIPPER_HOMING, GRIPPER_HOMED, GRIPPER_FAILED} <= set(PHRASES)
```

STARTED is said by the joint path, so it stays after the gripper lines; the joint code doesn't change.

- [ ] **Step 2:** Run. Expected: FAIL (ImportError on the phrase names).
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full suite passes.
- [ ] **Step 5: Commit** — `calibration: Start homes the gripper before the joint walk-through`

---

### Task 5: Deploy and hardware check

- [ ] **Step 1:** `./deploy.sh` (Robert has approved deploying). Expected log: `Gripper locked: no homed limits - press Start to home it`. R2/L2 do nothing.
- [ ] **Step 2:** With the gearing attached, Robert presses Start. Expected: "Homing gripper"; it opens to the stop, closes to the stop, returns open; "Gripper homed"; the log prints both stops and the stroke. Then the joint prompts. R2/L2 now move within the limits.
- [ ] **Step 3:** Failure check: Robert disconnects the gearing and presses Start, then Back to cancel the joints. Expected: "Gripper homing failed. Gripper locked" after about 15 s per leg; R2/L2 dead; still locked after `systemctl --user restart marty`.

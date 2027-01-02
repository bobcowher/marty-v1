# Robot Arm 1 — Arduino

5-DOF robotic arm controlled via Arduino Mega 2560, intended for reinforcement learning integration. Current phase: getting smooth continuous control working before adding encoders and RL.

## Hardware

- **Controller board:** Arduino Mega 2560 + RAMPS 1.4 shield (Elegoo)
- **Stepper drivers:** TMC2209 v3 (BigTreeTech) for X/Z/E0, DRV8825 for Y (shoulder)
- **Stepper motors:** NEMA 17 with planetary gearboxes (see Motor Models below)
- **Gripper:** SG90 servo (prototype — underpowered, pending replacement)
- **Gamepad:** 8BitDo Ultimate Wireless in X-input mode (hold X+Start on power-on)
- **Power supply:** 24V

### Motor Models

| Position | Model | Current | Gearbox | Status |
|----------|-------|---------|---------|--------|
| Base (X) | 17HS13-0404S-PG5 | 0.4A | 5:1 | Working |
| Shoulder (Y) | 17HS19-1684S-PG5 | 1.68A | 5.18:1 | Debugging (see Known Issues) |
| Elbow (Z) | TBD | — | — | Not yet installed |
| Wrist (E0) | TBD | — | — | Not yet installed |

**Shoulder motor specs (17HS19-1684S-PG5):**
- Phase resistance: 1.8Ω, Inductance: 3.2mH
- Holding torque: 52Ncm (motor only), gearbox max: 3Nm
- Purchased from StepperOnline via Amazon

### Motor Pinout

| Motor | STEP | DIR | ENABLE | Purpose         | Status      |
|-------|------|-----|--------|-----------------|-------------|
| X     | 54   | 55  | 38     | Base rotation   | Working     |
| Y     | 60   | 61  | 56     | Shoulder        | DRV8825 driver |
| Z     | 46   | 48  | 62     | Elbow           | Not yet used |
| E0    | 26   | 28  | 24     | Wrist           | Not yet used |
| E1    | 36   | 34  | 30     | (unused)        | Not yet used |

### Servo

- **Pin:** D11 (RAMPS S0 servo header — first slot, next to reset button)
- **Power:** RAMPS servo power jumper must bridge the blank pin to 5V (left-to-middle)
- **Range:** 0–180°, starts at 90°, 2° per step

### DRV8825 Driver (Y/Shoulder)

The shoulder motor (17HS19-1684S-PG5, 1.68A) uses a DRV8825 instead of TMC2209 due to torque issues with TMC2209 standalone mode.

**Vref setting:**
```
Vref = I_limit × 0.5 = 1.68 × 0.5 = 0.84V
```
Start at 0.7V and increase if needed. Measure between potentiometer and GND.

**Microstepping (via MS1/MS2/MS3 jumpers):**

| MS1 | MS2 | MS3 | Microsteps |
|-----|-----|-----|------------|
| Low | Low | Low | Full step |
| High | Low | Low | 1/2 |
| Low | High | Low | 1/4 |
| High | High | Low | 1/8 |
| Low | Low | High | 1/16 |
| High | High | High | 1/32 |

With MS1+MS2 jumpered (matching other slots), DRV8825 runs at 1/8 microstepping.

## Architecture

- `firmware/firmware.ino` — Arduino: non-blocking velocity control via `micros()` timing, servo via `Servo.h`
- `main.py` — 50Hz control loop; Start locks a calibration zero, Back goes home; publishes state (5557), takes commands (5558) and client actions (5560)
- `core/` — runs on the robot
  - `robot.py` — `Arm` class: serial interface, sends `MOVE` commands, tracks position
  - `gripper.py` — bus-servo gripper driver and homing
  - `controller.py` — 8BitDo joystick mapping with deadzone and scaling
  - `calibration.py` — set one joint's zero, and its spoken prompts
  - `dashboard_link.py` — state out (5557), commands in (5558): calibration, sessions, Bluetooth
  - `poses.py` — saved poses, the rules for moving to one, and the move itself
  - `bluetooth.py`, `bt_worker.py` — pad pairing via bluetoothctl, on worker threads so the loop never waits
- `voice/` — robot voice, on marty: `serve.py` waits for the wake word ("marty") on the webcam's mic, takes a spoken command, and speaks what `main.py` publishes; `link.py` is `main.py`'s publishing side
  - `control_link.py` — clients (envs, recorders) on PULL 5560: actions held 100 ms, one controller, the robot's pad wins
  - `session.py` — the demo-recording session (task, phase) the station drives
- `marty_client/` — the interface layer: `Marty`, one connection to the robot (state, actions, commands, one camera stream). The env, the station and a deployment runtime all use it
- `marty_gym/` — `MartyEnv`, a Gym env on `Marty`, plus the wire protocol and pad mapping it shares with main.py
- `station/` — the web app, run where demos are collected (`./station.sh`, http://localhost:8090): the HUD, this machine's pad driving the arm, and the demo recorder. Talks to marty over the network; marty runs no web server
- `marty_mcp/` — agent tools (MCP): see the workspace, go to saved poses, run a task and follow it (see Poses)
- `vla_server/` — on lab, runs the learned policy on a typed or spoken command. Every run is recorded by `recorder.py` in `runs/` beside `--state-file` (`/var/lib/marty-vla/runs` on lab), one folder per run named by lab's local time: `frames.mjpeg` (the picture at every step; the policy looks at one in every STEPS PER PLAN), `steps.jsonl` (per step: joints, gripper, the action it asked for and the one the arm was sent) and `run.json` (task, model, result). Kept 7 days (`--keep-runs-days`, 0 for none). They are never training data
- `pyproject.toml` — pip-installs `marty_gym`, `marty_client` and `station` (`pip install -e '.[station]'` for the station's extras)
- `tools/` — run by hand from the repo root, e.g. `python -m tools.encoder_check`
  - `check_home.py` — `deploy.sh` runs it to refuse a flash unless the arm is at home
  - `encoder_check.py` — moves the shoulder ~9° and back, compares encoder change to step count
- `docs/` — `hardwarespec.md` (VREF and wiring reference) and old `lsusb` snapshots
- `firmware/i2c_scan/` — bring-up sketch: scans the mux and prints raw AS5600 readings
- `build.sh` — compile and upload via arduino-cli

## Controls (8BitDo Ultimate)

| Input               | Action            |
|---------------------|-------------------|
| Left stick X        | Base rotation     |
| Left stick Y        | Shoulder          |
| Right stick Y       | Elbow (Z)         |
| Right stick X       | Wrist (E0)        |
| Left trigger (B5)   | Close gripper     |
| Right trigger (B6)  | Open gripper      |

Axes on the same stick are mutually exclusive (dominant axis wins) to prevent diagonal contamination.

## Serial Protocol

**Baud rate:** 115200, port `/dev/ttyACM1`

| Command                        | Description                              |
|-------------------------------|------------------------------------------|
| `MOVE x y z e0 servo\n`       | Set motor velocities + servo step        |
| `STOP 0 0 0 0 0\n`            | Stop all motors                          |

Motor speed values: signed µs delay between steps (smaller magnitude = faster, 0 = stopped).
Servo step: `-1` (close), `0` (hold), `+1` (open).

**Responses:**
- `READY` — on boot
- `MOVE OK x_period=N v5=N` — command acknowledged
- `SERVO step=N pos=N` — servo moved
- `STATE x y z e0 e1 gripper enc0 enc1 enc2 enc3 enc4\n` — broadcast every 100ms. Step counts, servo angle, then raw AS5600 angle per joint (0–4095; `-1` = no sensor, no magnet, or read error)
- `ERROR ...` — parse failure

## Build & Monitor

```bash
./build.sh                                              # Compile and upload
arduino-cli monitor -p /dev/ttyACM1 -c baudrate=115200  # Serial monitor
```

## Known Issues

### Y Motor (Shoulder) — Torque Issues with TMC2209
New shoulder motor (17HS19-1684S-PG5) had no torque with TMC2209 in standalone mode.
- **Ruled out:** firmware (pin 60 confirmed toggling), wiring, motor windings (1.9Ω per coil), gearbox (smooth), driver (tried fresh TMC2209)
- **Solution:** Switched to DRV8825 driver (see DRV8825 section above)

### Gripper (Prototype)
SG90 servo is too weak for the current gripper design and the sliders stick under load. Planned replacement: MG996R or a rack-and-pinion parallel jaw design.

### `stop()` Command Format
`robot.py`'s `stop()` method sends `STOP 0 0\n` (2 args) but the firmware parser requires 5 args. Currently unused — motors stop via the 150ms firmware watchdog.

## Calibrating Marty (quick start)

Each joint's range and home are fixed in `robot.py` (`JOINT_RANGES`). Calibrating a joint only sets where its zero is; the limits and home follow from that.

1. **Check the robot is up.** `ssh marty 'systemctl --user is-active marty marty-camera'` should say `active` twice. If not, run `./deploy.sh`.
2. **Start the station and open it:** `./station.sh`, then http://localhost:8090. Each joint has a gauge: its range as an arc, amber slow zones near the limits, a green home tick, the live angle and the saved zero.
3. **(Optional) start marty's voice** (`marty-voice.service` on the robot) so it speaks the prompts and takes spoken commands.
4. **Click Calibrate on a joint.** Marty says e.g. "Elbow: move to rest, then press Start". Jog the joint to its zero pose with the sticks:

   | Joint | Zero pose |
   |---|---|
   | Base | arm straight |
   | Shoulder | vertical |
   | Elbow | at rest |
   | Wrist tilt | straight, no tilt |
   | Wrist rotate | straight |

5. **Press Start** on the controller to lock it. The joint glows amber on the gauge and the arm drawing while it's being calibrated; the gauge flashes green on "Zero saved". Press Back to check it goes home.

Things to know:
- **Soft limits are off for the joint you're calibrating** (the others stay on). Watch the arm.
- **A zero more than 10° from the saved one** needs a second Start press. The page says "Press Start again to confirm"; Cancel or Back abandons it.
- **Back or Cancel** abandons a calibration; nothing is saved. Other joints are never touched.
- **Gripper:** its Home button runs the gripper's homing (it stalls into each hard stop). It no longer runs as part of calibration.
- **Checking the result:** `ssh marty cat marty-v1/calibration.json` holds only `zero_raw` per joint.

## Encoders

AS5600 magnetic encoders on each joint's output, behind a PCA9548A I2C mux (address 0x70) on the RAMPS I2C header (D20 SDA / D21 SCL / GND / 5V, right of Z-MAX). Mux channel = joint index: 0 base, 1 shoulder, 2 elbow, 3 wrist tilt, 4 wrist rotate. Shoulder (channel 1) and elbow (channel 2) are wired so far.

The firmware reads one encoder every 20ms in rotation at 400kHz, so a read never blocks stepping for long and every encoder is fresh on each STATE line.

**Mounting:** diametric magnet centred over the chip, on the chip side of the board. The shoulder bracket needed a 0.8mm card shim to clear the chip's "magnet too weak" flag; the reprinted mount plate should sit 1.2mm higher than the original. Run `./deploy.sh firmware/i2c_scan` to check AGC and status flags after any mounting change (`./deploy.sh firmware` to go back).

**Shoulder, measured:** 50:1 at 800 pulses/rev is 40,000 steps per joint revolution vs 4,096 encoder counts, about 9.8 steps per count. `encoder_check.py` agreed with the step count to within 2%. A positive shoulder action moves the arm *back*.

### Joint angles

`Arm.joint_pos()` returns degrees from vertical per joint, forward positive, `NaN` for joints without a calibrated encoder. The env exposes it as `info['joint_pos']` from `reset()` and `step()`; the shoulder is index 1.

Two per-joint signs in `robot.py` connect the pieces. `ANGLE_SIGN` sets which way is positive and `ACTION_SIGN` says which way a positive action turns the angle. Both are −1 for the shoulder (forward positive) and +1 for the elbow (positive from rest toward the far end); set them for each new joint before calibrating it.

### Calibration (station page + the robot pad)

`calibration.json` on the robot (not in git) stores only each joint's `zero_raw`, the raw encoder count at its zero pose. On load, `JOINT_RANGES` adds `min_limit`, `max_limit` and `home` (degrees from zero):

| Joint | Min | Max | Home |
|---|---|---|---|
| Base | −90 | +90 | 0 |
| Shoulder | −52.3 | +102.7 | −22.9 |
| Elbow | −5.8 | +137.4 | 0 |
| Wrist tilt | −90 | +90 | −51.9 |
| Wrist rotate | −90 | +90 | 0 |

**The base sensor is watched.** Its mount is held by four bolts, so `core/sensor_watch.py` compares it with the base motor: a reading that moves more than 2° while the motor is still means the sensor (or the base) shifted. marty says so, the station shows a red bar, and new demos are refused until you press DISMISS or zero the base again; a demo it happened in is saved with `base_slip` in its `calibration`. Policy runs and driving aren't affected. The alarm is kept in `sensor_slip.json`, so it survives a restart.

A joint without a saved zero has no limits or home (the base, until its encoder goes in). Home is the pose that sits well with gravity when power is off.

The station (`station/app.py`, port 8090 on the station machine) is a separate process, so a fault there can't stall the control loop. `main.py` publishes state as JSON on ZMQ PUB 5557 at 25 Hz (joints, calibration, gripper, the pad's sticks and buttons, the command sent this loop, homing) and answers commands on ZMQ REP 5558: `{"cmd": "calibrate", "joint": j}`, `{"cmd": "home_gripper"}`, `{"cmd": "cancel"}`, `{"cmd": "set_task", ...}`, `{"cmd": "session", ...}`, and `{"cmd": "bt", "action": "devices|scan|pair|connect|forget", "mac": ...}` (Bluetooth jobs start at once and run on a worker thread; `devices` returns the job's result when it's done).

The page (`station/static/`: `index.html`, `hud.css`, `hud.js`) gets that state over server-sent events (`GET /api/stream`; `GET /api/state` for a single snapshot). On screen:

- **Header:** link status, mode (DRIVING / HOMING / CALIBRATING / IDLE), pad status (green live, amber "center sticks", red none), update rate.
- **Camera:** the live feed from the camera service (below), with resolution and fps; static and "NO SIGNAL" when it isn't running.
- **Arm side view:** shoulder, elbow and tilt drawn live, plus a dial for wrist rotate. A joint with no reading is drawn dashed at home. Link lengths are rough (`LINK` in `hud.js`); if a joint draws mirrored compared to the real arm, flip its entry in `DRAW_SIGN`.
- **Controller:** both sticks (labelled with the joint each axis drives), every button, and a bar per joint showing the command main.py sent, homing included.
- **LINK LOST** greys the screen when no state has arrived for 2 s.

Prompts are printed to the journal (`journalctl --user-unit marty -f`) and spoken through the voice client (below).

### Poses

On the station's CONFIGURATION tab, jog the arm somewhere, name it and SAVE CURRENT POSE; GO takes it back there. Poses and rules are kept on marty in `poses.json` (not in git). The gripper isn't part of a pose, and pose moves never touch it.

If only the MOVE DIRECTLY joints differ, the arm goes straight to the pose. Otherwise it folds to home, then unfolds one joint at a time in UNFOLD ORDER. Nothing checks for obstacles: the rules only say what order the joints go in, so try a new pose or order at a low SPEED first. Homing has its own fixed order and isn't affected.

Marty says "Moving" a second before it goes. Moving the robot's pad, HOME, any client driving the arm, a blocked joint or the asking client going quiet all stop it. The spoken "stop" does not: it only ends policy runs.

**Agent tools.** `marty_mcp` is an MCP server, for any MCP client, with `look`, `look_from`, `scan` (the pose with the base turned SCAN ANGLE either way), `list_poses`, `go_home`, `run_task`, `run_status` and `stop_run` for the VLA policy, `list_runs` and `view_run` to see why a recorded run failed, and `list_models` and `load_model` to switch its checkpoint. It can't jog joints or save poses. It talks only to the station's web API (8090). Full setup and the API it uses: the station's DOCS page (`/docs`). On the machine running the agent:

```bash
pip install -e '.[mcp]'
claude mcp add marty -- "$(which python)" -m marty_mcp    # --station http://<host>:8090 if not lab.local
```

### Camera

A Logitech C920 (on a tripod for now). `camera/service.py` runs as its own service (`marty-camera`), owns the camera and publishes every frame on ZMQ PUB 5559 as a JSON header (`seq`, `t`, `width`, `height`, `format`, `device`) plus the camera's JPEG bytes, unchanged. `t` is `time.monotonic()` on marty, the same clock as `state['t']` from main.py, so frames pair with joint state and actions. Gaps in `seq` are dropped frames: a slow reader never slows the camera.

Settings are fixed for training data: 640x360 @ 30 fps (16:9 shows the full sensor width; 640x480 crops the sides), autofocus off (`FOCUS` in `camera/service.py`), frame rate held at 30 in dim light; auto exposure and white balance on.

Reading frames (on marty or over the network):

```python
from camera.client import CameraClient
cam = CameraClient("tcp://marty.local:5559")
frame = cam.latest()          # newest frame (a policy), or None after 1 s
for frame in cam.frames():    # every frame in order (a recorder)
    rgb = frame.image()       # H x W x 3 uint8
```

The station shares one camera subscription between the recorder and the page: it relays frames to the page at `/video` and reports `/api/camera`. Frames are re-encoded at JPEG quality 80 on marty (~31 KiB at 640x360), because Wi-Fi is the bottleneck.

### Voice

`voice/` speaks text in a small-robot voice: Piper TTS, then a filter in `voice/effects.py` (pitch up, warble, ring-mod buzz, bit-crush grit, small-speaker band-pass). Phrases are cached as WAVs in `~/.cache/marty-voice` and played with `aplay`. It knows nothing about the arm, so it can move onto the robot once it has a speaker.

`main.py` publishes each prompt over ZMQ (PUB, port 5556); `voice/serve.py` on the robot speaks it, and waits for its name on the webcam's mic (Vosk, with a short word list that includes lookalikes such as "party", so those don't wake it). It runs as `marty-voice.service` beside `main.py`, so rendering speech never touches the arm's loop:

```bash
pip install piper-tts vosk
python -m piper.download_voices en_US-lessac-medium --data-dir ~/.local/share/piper-voices
mkdir -p ~/.local/share/vosk && cd ~/.local/share/vosk   # ~40 MB
curl -sSL -O https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip && unzip -q vosk-model-small-en-us-0.15.zip
python -m voice.serve
```

Say "Marty" (or "Hey Marty") and pause; it chimes, then say what to do:

- Anything, e.g. "pick up the orange cube": Whisper transcribes it and lab runs it, like the RUN tab.
- "Stop" ends the run. "Go home" ends it and homes the arm. "Marty, stop" and "Marty, go home" also work in one breath.
- During a run only stop and home count; everything else is ignored, silently.

Spoken stop goes over WiFi to lab. HOME on the robot's own pad doesn't, so that is the safety switch: it also ends whatever was running.

Each time it hears its name the journal gets a `VOICE: heard 'marty'` line (`journalctl --user-unit marty-voice -f`). `python tools/mic_check.py [seconds]` records from the webcam's mic and prints its level, for checking how loud the motors are on it. Marty drains the mic of its own voice after speaking, so it can't wake itself.

### Go home (Back button)

Drives joints with a saved home to it using the encoder, **one at a time in this order: wrist rotate, shoulder, base, elbow, wrist tilt** (`HOME_ORDER`), to avoid running into things. Each goes at up to ~8°/s, slowing within 10° and stopping within 1°. Joints without a home are skipped. Any stick input cancels. It stops if an encoder reading drops out.

### Soft limits

Enforced in `Arm.step()`, which every action goes through (robot pad, homing, and network clients via `core/control_link.py`), so an agent can't bypass them. They're off only for the joint being calibrated.

- Within 10° of a limit, motion toward it is capped at ~5°/s
- 1° short of a limit, motion toward it is blocked; motion away is always allowed
- A joint with limits but no encoder reading can't move at all

The margins cover encoder latency: the reading reaches Python up to ~200ms late. Measured stops on the shoulder land 0.4–0.6° inside the limit.

These are software limits. If Python dies mid-move, the firmware's 150ms command watchdog is what stops the motors.

## Recording demos (the station)

Run the station on the machine that collects demos, with a pad plugged into that machine:

    ./station.sh [--robot marty.local] [--no-gripper] [--root dataset]

Open http://localhost:8090. The station pad drives the arm whenever the station runs; the robot's own pad still overrides it, and calibration jogging stays on the robot pad. On the RECORD tab type a task, then press Start on the station pad (or START on the page). Start again = done; 20 more steps are recorded as done, then the arm homes. The right face button keeps the demo, the left discards it (Xbox B / X, 8BitDo A / Y). Back goes home and discards. D-pad marks a fumble. ⇄ in the DATASET table ties a task to the one that undoes it (kept in `linked_tasks.json` in `--root`); between demos the bottom face button (Xbox A, 8BitDo B) then swaps between the two, one buzz for swapped, two for not. Shards land in `--root` (the `dataset/` symlink by default, see marty-v1-data for the format and loader).

Setup on a new station machine: `pip install -e '.[station]'` into the conda env `station.sh` activates (`marty-v1`).

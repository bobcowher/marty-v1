#include <Servo.h>
#include <Wire.h>

// Motor 1 - Base

#define EN_PIN_MTR_1    38
#define STEP_PIN_MTR_1  54
#define DIR_PIN_MTR_1   55

#define X_STEP_PIN         54
#define X_DIR_PIN          55
#define X_ENABLE_PIN       38

#define Y_STEP_PIN         60
#define Y_DIR_PIN          61
#define Y_ENABLE_PIN       56

#define Z_STEP_PIN         46
#define Z_DIR_PIN          48
#define Z_ENABLE_PIN       62

#define E0_STEP_PIN        26
#define E0_DIR_PIN         28
#define E0_ENABLE_PIN      24

#define E1_STEP_PIN        36
#define E1_DIR_PIN         34
#define E1_ENABLE_PIN      30

#define GRIPPER_PIN        11

#define STATE_UPDATE_MS 100  // Send state updates every 2s (for debugging)
#define MIN_STEP_PERIOD 200  // Minimum µs between steps (safety floor)
#define COMMAND_TIMEOUT_MS 150  // Stop motors if no command received

// Acceleration ramp, per motor (accel 0 = jump straight to the commanded rate).
// Wrist rotate (E1, NEMA 11, direct drive) stalls on instant starts above
// ~1700 steps/s and tops out at 3333-4000 steps/s even ramped (bench, 2026-11-29).
#define RAMP_INTERVAL_US 1000
#define RAMP_START_RATE 800.0   // steps/s it may jump to from rest; clean up to 1250
#define E1_ACCEL 4000.0         // steps/s^2
#define E1_MAX_RATE 1200.0      // steps/s cap; faster stalls against cable drag (2026-11-30)
#define SERVO_STEP_SIZE 2  // Degrees per servo step command
#define SERVO_MIN 0
#define SERVO_MAX 180

// AS5600 encoders behind a PCA9548A mux; mux channel = joint index
#define MUX_ADDR      0x70
#define AS5600_ADDR   0x36
#define REG_STATUS    0x0B  // STATUS then RAW_ANGLE (0x0C-0x0D), read as one block
#define NUM_ENCODERS  5
#define ENCODER_READ_MS (STATE_UPDATE_MS / NUM_ENCODERS)  // one encoder per slot, all fresh each STATE

// Motor state
struct Motor {
  int step_pin;
  int dir_pin;
  unsigned long step_period;  // µs between steps (0 = stopped)
  unsigned long next_step_time;
  bool step_pin_high;
  long position;
  int dir;  // 1 or -1
  // Ramped motors only (globals start zeroed: no ramp, no cap)
  float rate;         // current signed steps/s
  float target_rate;  // commanded signed steps/s
  float accel;        // steps/s^2; 0 = instant
  float max_rate;     // steps/s; 0 = no cap
};

Motor motor_x;
Motor motor_y;
Motor motor_z;
Motor motor_e0;
Motor motor_e1;
Servo gripper;
int gripper_position = 90;

// Raw encoder angle 0-4095, or why there is none:
// -1 no sensor answering, -2 no magnet, -3 read failed, -4 mux not answering
bool encoder_found[NUM_ENCODERS];
int encoder_raw[NUM_ENCODERS];
int next_encoder = 0;

// Timing
unsigned long last_state_time = 0;
unsigned long last_command_time = 0;
unsigned long last_encoder_time = 0;

bool selectMuxChannel(uint8_t ch) {
  Wire.beginTransmission(MUX_ADDR);
  Wire.write(1 << ch);
  return Wire.endTransmission() == 0;
}

int readEncoder(uint8_t ch) {
  if (!selectMuxChannel(ch)) return -4;
  Wire.beginTransmission(AS5600_ADDR);
  Wire.write(REG_STATUS);
  if (Wire.endTransmission(false) != 0) return -1;
  if (Wire.requestFrom((uint8_t)AS5600_ADDR, (uint8_t)3) != 3) return -3;
  uint8_t status = Wire.read();
  int raw = ((Wire.read() << 8) | Wire.read()) & 0x0FFF;
  if (!(status & 0x20)) return -2;  // MD: no magnet detected
  return raw;
}

void setupEncoders() {
  Wire.begin();
  Wire.setClock(400000);
  Wire.setWireTimeout(3000, true);  // don't hang the step loop on a stuck bus
  for (int i = 0; i < NUM_ENCODERS; i++) {
    encoder_found[i] = false;
    encoder_raw[i] = -1;
    if (selectMuxChannel(i)) {
      Wire.beginTransmission(AS5600_ADDR);
      encoder_found[i] = (Wire.endTransmission() == 0);
    }
  }
}

void setup() {
  Serial.begin(115200);

  pinMode(X_STEP_PIN, OUTPUT);
  pinMode(X_DIR_PIN, OUTPUT);
  pinMode(X_ENABLE_PIN, OUTPUT);

  pinMode(Y_STEP_PIN, OUTPUT);
  pinMode(Y_DIR_PIN, OUTPUT);
  pinMode(Y_ENABLE_PIN, OUTPUT);

  pinMode(Z_STEP_PIN, OUTPUT);
  pinMode(Z_DIR_PIN, OUTPUT);
  pinMode(Z_ENABLE_PIN, OUTPUT);

  pinMode(E0_STEP_PIN, OUTPUT);
  pinMode(E0_DIR_PIN, OUTPUT);
  pinMode(E0_ENABLE_PIN, OUTPUT);

  pinMode(E1_STEP_PIN, OUTPUT);
  pinMode(E1_DIR_PIN, OUTPUT);
  pinMode(E1_ENABLE_PIN, OUTPUT);

  digitalWrite(X_ENABLE_PIN, LOW);   // Enable driver
  digitalWrite(Y_ENABLE_PIN, LOW);   // Enable driver
  digitalWrite(Z_ENABLE_PIN, LOW);   // Enable driver
  digitalWrite(E0_ENABLE_PIN, LOW);  // Enable driver
  digitalWrite(E1_ENABLE_PIN, LOW);  // Enable driver

  // gripper.attach(GRIPPER_PIN);  // Uncomment when servo is connected
  // gripper.write(90);
  // Initialize motor structs
  motor_x.step_pin = X_STEP_PIN;
  motor_x.dir_pin = X_DIR_PIN;
  motor_x.step_period = 0;
  motor_x.next_step_time = 0;
  motor_x.step_pin_high = false;
  motor_x.position = 0;
  motor_x.dir = 1;

  motor_y.step_pin = Y_STEP_PIN;
  motor_y.dir_pin = Y_DIR_PIN;
  motor_y.step_period = 0;
  motor_y.next_step_time = 0;
  motor_y.step_pin_high = false;
  motor_y.position = 0;
  motor_y.dir = 1;

  motor_z.step_pin = Z_STEP_PIN;
  motor_z.dir_pin = Z_DIR_PIN;
  motor_z.step_period = 0;
  motor_z.next_step_time = 0;
  motor_z.step_pin_high = false;
  motor_z.position = 0;
  motor_z.dir = 1;
    
  motor_e0.step_pin = E0_STEP_PIN;
  motor_e0.dir_pin = E0_DIR_PIN;
  motor_e0.step_period = 0;
  motor_e0.next_step_time = 0;
  motor_e0.step_pin_high = false;
  motor_e0.position = 0;
  motor_e0.dir = 1;

  motor_e1.step_pin = E1_STEP_PIN;
  motor_e1.dir_pin = E1_DIR_PIN;
  motor_e1.step_period = 0;
  motor_e1.next_step_time = 0;
  motor_e1.step_pin_high = false;
  motor_e1.position = 0;
  motor_e1.dir = 1;
  motor_e1.accel = E1_ACCEL;
  motor_e1.max_rate = E1_MAX_RATE;

  setupEncoders();

  Serial.println("READY");
}

// Run at a signed step rate now (ramped motors).
void applyRate(Motor &m, float r) {
  if (r == 0) {
    m.step_period = 0;
    return;
  }
  // Always write the pin: it starts LOW while dir starts at +1
  m.dir = r > 0 ? 1 : -1;
  digitalWrite(m.dir_pin, m.dir > 0 ? HIGH : LOW);
  m.step_period = (unsigned long)(1000000.0 / fabs(r));
}

// Safety stop: instant, never ramped (STOP command and the watchdog).
void stopMotor(Motor &m) {
  m.rate = 0;
  m.target_rate = 0;
  m.step_period = 0;
}

// Move a ramped motor's rate toward its target by at most accel * dt.
// From rest it may jump to RAMP_START_RATE; it never reverses directly, but
// slows to RAMP_START_RATE, stops, and starts again the other way.
void rampMotor(Motor &m, float dt) {
  if (m.accel == 0) return;
  float r = m.rate, t = m.target_rate, dv = m.accel * dt;
  if (r == 0) {
    if (t == 0) return;
    r = t > 0 ? min(t, RAMP_START_RATE) : max(t, -RAMP_START_RATE);
  } else if (t == 0 || (r > 0) != (t > 0)) {
    float mag = fabs(r) - dv;  // slowing to a stop, or before reversing
    r = mag <= RAMP_START_RATE ? 0 : (r > 0 ? mag : -mag);
  } else {
    r += constrain(t - r, -dv, dv);
  }
  m.rate = r;
  applyRate(m, r);
}

void setVelocity(Motor &m, int speed) {
  if (m.accel > 0) {
    // Ramped: speed is a signed step period in us; set the target rate only
    float t = 0;
    if (speed != 0) {
      unsigned long period = abs(speed) < MIN_STEP_PERIOD ? MIN_STEP_PERIOD : abs(speed);
      t = 1000000.0 / period;
      if (m.max_rate > 0 && t > m.max_rate) t = m.max_rate;
      if (speed < 0) t = -t;
    }
    m.target_rate = t;
    return;
  }

  if (speed == 0) {
    m.step_period = 0;  // stopped
    return;
  }

  // Set direction
  if (speed > 0) {
    digitalWrite(m.dir_pin, HIGH);
    m.dir = 1;
  } else {
    digitalWrite(m.dir_pin, LOW);
    m.dir = -1;
  }

  // Set period with safety floor
  int period = abs(speed);
  m.step_period = (period < MIN_STEP_PERIOD) ? MIN_STEP_PERIOD : period;
}

void updateMotor(Motor &m) {
  unsigned long now = micros();
  if (m.step_period == 0) {  // stopped
    // Keep the schedule current: after 35.8 min idle a stale next_step_time makes
    // (long)(now - next_step_time) negative, and the motor ignored commands for up to
    // another 35.8 min (2026-12-07)
    m.next_step_time = now;
    return;
  }

  if ((long)(now - m.next_step_time) >= 0) {  // wrap-safe: micros() wraps every 71.6 min
    // Toggle step pin
    m.step_pin_high = !m.step_pin_high;
    digitalWrite(m.step_pin, m.step_pin_high ? HIGH : LOW);

    // Count steps on falling edge
    if (!m.step_pin_high) {
      m.position += m.dir;
    }

    m.next_step_time = now + (m.step_period / 2);
  }
}

void parseCommand(String input) {
  input.trim();

  int firstSpace  = input.indexOf(' ');
  int secondSpace = input.indexOf(' ', firstSpace + 1);
  int thirdSpace  = input.indexOf(' ', secondSpace + 1);
  int fourthSpace = input.indexOf(' ', thirdSpace + 1);
  int fifthSpace  = input.indexOf(' ', fourthSpace + 1);
  int sixthSpace  = input.indexOf(' ', fifthSpace + 1);

  if (firstSpace == -1 || secondSpace == -1 || thirdSpace == -1 ||
      fourthSpace == -1 || fifthSpace == -1 || sixthSpace == -1) {
    Serial.println("ERROR Invalid format");
    return;
  }

  String command = input.substring(0, firstSpace);
  int value1 = input.substring(firstSpace + 1,  secondSpace).toInt();
  int value2 = input.substring(secondSpace + 1, thirdSpace).toInt();
  int value3 = input.substring(thirdSpace + 1,  fourthSpace).toInt();
  int value4 = input.substring(fourthSpace + 1, fifthSpace).toInt();
  int value5 = input.substring(fifthSpace + 1,  sixthSpace).toInt();
  int value6 = input.substring(sixthSpace + 1).toInt();

  if (command == "MOVE") {
    setVelocity(motor_x,  value1);
    setVelocity(motor_y,  value2);
    setVelocity(motor_z,  value3);
    setVelocity(motor_e0, value4);
    setVelocity(motor_e1, value5);
    if (value6 != 0) {
      gripper_position = constrain(gripper_position + value6 * SERVO_STEP_SIZE, SERVO_MIN, SERVO_MAX);
      gripper.write(gripper_position);
      Serial.println("SERVO step=" + String(value6) + " pos=" + String(gripper_position));
    }
    last_command_time = millis();
    Serial.println("MOVE OK x=" + String(motor_x.step_period) + " y=" + String(motor_y.step_period) + " z=" + String(motor_z.step_period) + " e0=" + String(motor_e0.step_period) + " e1=" + String(motor_e1.step_period));
  } else if (command == "STOP") {
    stopMotor(motor_x);
    stopMotor(motor_y);
    stopMotor(motor_z);
    stopMotor(motor_e0);
    stopMotor(motor_e1);
  } else {
    Serial.println("ERROR Unknown command: " + command);
  }
}

void loop() {
  unsigned long now = millis();

  // Check for new commands (non-blocking)
  if (Serial.available() > 0) {
    String input = Serial.readStringUntil('\n');
    Serial.println("GOT: [" + input + "]");
    parseCommand(input);
  }

  // Watchdog: stop motors if no command received recently
  // Re-read time here since parseCommand updates last_command_time
  unsigned long watchdog_now = millis();
  if (last_command_time > 0 && (watchdog_now - last_command_time) > COMMAND_TIMEOUT_MS) {
    // stopMotor also clears ramp state, or a ramped motor would start up again
    stopMotor(motor_x);
    stopMotor(motor_y);
    stopMotor(motor_z);
    stopMotor(motor_e0);
    stopMotor(motor_e1);
  }

  // Acceleration ramps
  static unsigned long last_ramp_us = micros();
  unsigned long ramp_now = micros();
  if (ramp_now - last_ramp_us >= RAMP_INTERVAL_US) {
    rampMotor(motor_e1, (ramp_now - last_ramp_us) / 1000000.0);
    last_ramp_us = ramp_now;
  }

  // Update motors (non-blocking, runs continuously)
  updateMotor(motor_x);
  updateMotor(motor_y);
  updateMotor(motor_z);
  updateMotor(motor_e0);
  updateMotor(motor_e1);

  // Read one encoder per slot so a single loop never blocks stepping for long
  if (now - last_encoder_time >= ENCODER_READ_MS) {
    // Every channel, every pass: a missing sensor NACKs at once, and one plugged in
    // after boot shows up without a reset
    encoder_raw[next_encoder] = readEncoder(next_encoder);
    next_encoder = (next_encoder + 1) % NUM_ENCODERS;
    last_encoder_time = now;
  }

  // Send state updates periodically
  // STATE <x> <y> <z> <e0> <e1> <gripper> <enc0> <enc1> <enc2> <enc3> <enc4>
  if (now - last_state_time >= STATE_UPDATE_MS) {
    String state = "STATE " + String(motor_x.position) + " " + String(motor_y.position) + " " + String(motor_z.position) + " " + String(motor_e0.position) + " " + String(motor_e1.position) + " " + String(gripper_position);
    for (int i = 0; i < NUM_ENCODERS; i++) {
      state += " " + String(encoder_raw[i]);
    }
    Serial.println(state);
    last_state_time = now;
  }
}

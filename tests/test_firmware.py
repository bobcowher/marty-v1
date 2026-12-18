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


def _extract(code, start):
    """The text from `start` through its matching closing brace (and a trailing ';')."""
    i = code.index(start)
    depth, j = 0, code.index('{', i)
    while True:
        depth += {'{': 1, '}': -1}.get(code[j], 0)
        j += 1
        if depth == 0:
            return code[i:j] + (';' if code[j:j + 1] == ';' else '')


HARNESS = r'''
#include <cstdint>
#include <cstdio>
#include <cstdlib>
static uint32_t fake_us = 0;
uint32_t micros() { return fake_us; }
void digitalWrite(int, int) {}
#define HIGH 1
#define LOW 0
%(motor)s
%(update)s
int main(int argc, char **argv) {
  Motor m = {};
  m.dir = 1;                               // setVelocity always sets one
  m.step_period = 1000;                    // 1000 steps/s
  fake_us = strtoul(argv[1], 0, 10);       // when the motor last ran
  for (int i = 0; i < 4000; i++) { updateMotor(m); fake_us += 10; }   // run 40 ms
  m.step_period = 0;                       // stop
  fake_us += strtoul(argv[2], 0, 10);      // sit idle this long
  for (int i = 0; i < 100; i++) updateMotor(m);
  long before = m.position;
  m.step_period = 1000;                    // command it again
  for (int i = 0; i < 4000; i++) { updateMotor(m); fake_us += 10; }   // 40 ms more
  printf("%%d\n", (int)(m.position - before));
}
'''


def _steps_after_idle(tmp_path, start_us, idle_us):
    import subprocess
    code = re.sub(r'//.*', '', FIRMWARE.read_text())
    src = HARNESS % {'motor': _extract(code, 'struct Motor {'), 'update': _extract(code, 'void updateMotor(')}
    # The Mega's long is 32 bits; make the host's match so wrap behaves the same
    src = re.sub(r'\bunsigned long\b', 'uint32_t', src)
    src = re.sub(r'\(long\)', '(int32_t)', src)
    src = re.sub(r'^(\s*)long\b', r'\1int32_t', src, flags=re.M)
    (tmp_path / 'h.cpp').write_text(src)
    subprocess.run(['g++', '-o', str(tmp_path / 'h'), str(tmp_path / 'h.cpp')], check=True)
    out = subprocess.run([str(tmp_path / 'h'), str(start_us), str(idle_us)], capture_output=True, text=True, check=True)
    return int(out.stdout)


def test_a_motor_steps_again_after_sitting_idle(tmp_path):
    # 2026-12-07: idle for 36-72 min, every joint ignored commands while the encoders
    # read fine. A stopped motor kept its last next_step_time; past 2^31 us (35.8 min)
    # (long)(now - next_step_time) reads negative and it never stepped.
    minute = 60_000_000
    for start in (0, 4_000_000_000):             # also straddle the 32-bit wrap
        for idle in (0, 30 * minute, 40 * minute, 60 * minute, 80 * minute):
            steps = _steps_after_idle(tmp_path, start, idle)
            assert 35 <= steps <= 41, (start, idle // minute, steps)   # ~40 steps in 40 ms

import json

import pytest

from core.sensor_watch import SensorWatch

DEG = 4096 / 360


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / 'sensor_slip.json')


def feed(watch, readings, start=0.0, zero=1379):
    """readings: (motor steps, encoder degrees) at 10 Hz, as the Mega sends them.
    The times the watch said the sensor had just slipped."""
    fired = []
    for i, (steps, deg) in enumerate(readings):
        raw = -1 if deg is None else round(1379 + deg * DEG) % 4096
        if watch.update(i, steps, raw, zero, start + i * .1):
            fired.append(round(start + i * .1, 1))
    return fired


def test_a_reading_that_moves_with_the_motor_still_is_a_slip(path):
    w = SensorWatch(path)
    assert feed(w, [(0, 0.0)] * 10 + [(0, 8.0)] * 10) == [1.1]  # its second reading, and only once
    assert w.slip['moved'] == pytest.approx(8.0, abs=.1)


def test_turning_the_base_is_not_a_slip_even_with_a_late_encoder(path):
    turning = [(130 * i, max(0, i - 2) * 1.0) for i in range(40)]  # 200 ms behind
    stopped = [(130 * 39, min(39.0, 38.0 + i)) for i in range(20)]
    assert feed(SensorWatch(path), [(0, 0.0)] * 10 + turning + stopped) == []


def test_small_wobble_and_a_single_bad_reading_are_not_slips(path):
    readings = [(0, 0.0)] * 10 + [(0, 1.3)] * 5 + [(0, 40.0)] + [(0, -1.3)] * 5
    assert feed(SensorWatch(path), readings) == []


def test_a_small_shift_that_stays_is_a_slip(path):
    assert feed(SensorWatch(path), [(0, 0.0)] * 10 + [(0, 2.5)] * 5)


def test_a_slip_across_a_dropout_and_across_the_4095_wrap_is_seen(path):
    assert feed(SensorWatch(path), [(0, 0.0)] * 10 + [(0, None)] * 5 + [(0, 5.0)] * 5)
    wrap = 360 - 1379 / DEG  # raw 4096 -> 0
    assert feed(SensorWatch(path + '2'), [(0, wrap - .5)] * 10 + [(0, wrap + .5)] * 10) == []


def test_the_same_state_read_twice_is_one_reading(path):
    w = SensorWatch(path)
    feed(w, [(0, 0.0)] * 10)
    assert not any(w.update(10, 0, 3000, 1379, 1.0 + i * .02) for i in range(5))


def test_a_slip_survives_a_restart_until_dismissed(path):
    feed(SensorWatch(path), [(0, 0.0)] * 10 + [(0, 8.0)] * 5)
    again = SensorWatch(path)
    assert again.slip['moved'] == pytest.approx(8.0, abs=.1)
    again.clear()
    assert again.slip is None and SensorWatch(path).slip is None


def test_after_a_dismissal_the_new_reading_is_the_normal_one(path):
    w = SensorWatch(path)
    feed(w, [(0, 0.0)] * 10 + [(0, 8.0)] * 5)
    w.clear()
    assert feed(w, [(0, 8.0)] * 20, start=5.0) == []
    assert feed(w, [(0, 0.0)] * 5, start=7.0)


def test_a_new_zero_dismisses_it(path):
    w = SensorWatch(path)
    feed(w, [(0, 0.0)] * 10 + [(0, 8.0)] * 5)
    feed(w, [(0, 8.0)], start=5.0, zero=1470)
    assert w.slip is None


def test_an_unreadable_file_still_counts_as_a_slip(path):
    open(path, 'w').write('{"mov')  # power cut while writing it
    assert SensorWatch(path).slip is not None


def test_a_slip_that_cannot_be_saved_still_shows(tmp_path):
    w = SensorWatch(str(tmp_path / 'no such folder' / 'slip.json'))
    assert feed(w, [(0, 0.0)] * 10 + [(0, 8.0)] * 5)
    assert w.slip and json.dumps(w.slip)

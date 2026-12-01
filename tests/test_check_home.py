from tools.check_home import home_problems, parse_encoders

CAL = {1: {'zero_raw': 1000, 'home': 0.0}, 2: {'zero_raw': 2000, 'home': 0.0}}


def test_at_home_is_safe():
    assert home_problems(CAL, [-1, 1000, 2000, -1, -1]) == []


def test_off_home_joint_is_named():
    # joint 1 is 100 counts (~8.8 deg) off
    problems = home_problems(CAL, [-1, 1100, 2000, -1, -1])
    assert len(problems) == 1 and problems[0].startswith("joint 1:")


def test_missing_encoder_is_not_safe():
    assert home_problems(CAL, [-1, 1000, -1, -1, -1]) == ["joint 2: no encoder reading"]


def test_no_state_is_not_safe():
    assert home_problems(CAL, None)


def test_no_calibration_is_not_safe():
    assert home_problems({}, [0] * 5)
    assert home_problems({1: {'zero_raw': 1000}}, [0] * 5)


def test_uncalibrated_joint_is_ignored():
    assert home_problems(CAL, [123, 1000, 2000, 456, 789]) == []


def test_parse_encoders():
    assert parse_encoders("STATE 0 0 0 0 0 0 1 2 3 4 5") == [1, 2, 3, 4, 5]
    assert parse_encoders("STATE 0 0 0 0 0 0") is None
    assert parse_encoders("STATE 0 0 0 0 0 0 1 2 x 4 5") is None
    assert parse_encoders("garbage") is None

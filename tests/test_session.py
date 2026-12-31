from core import robot
from core.session import MAX_TASK_CHARS, Session, start_error
from test_calibration import make_arm


def started(task="pick up the cup"):
    s = Session()
    assert s.set_task(task) is None
    assert s.command('start') is None
    return s


def test_full_cycle():
    s = started()
    phases = [s.phase]
    for cmd in ('done', 'held', 'keep'):
        assert s.command(cmd) is None
        phases.append(s.phase)
    assert phases == ['recording', 'done_hold', 'review', 'idle']
    assert s.episode == 1 and s.event_seq == 4 and s.last_event == 'keep'
    assert s.state() == {'task': 'pick up the cup', 'phase': 'idle', 'episode': 1, 'event_seq': 4,
                         'last_event': 'keep', 'fumble': False}


def test_discard_from_each_active_phase():
    for steps in ([], ['done'], ['done', 'held']):
        s = started()
        for cmd in steps:
            s.command(cmd)
        assert s.command('discard') is None
        assert s.phase == 'idle'


def test_wrong_phase_commands_are_refused():
    cases = [(started(), 'keep'), (Session(), 'done'), (started(), 'held'), (Session(), 'fumble')]
    for s, cmd in cases:
        before = s.state()
        error = s.command(cmd)
        assert error is not None and error.startswith("can't"), error
        assert s.state() == before
    assert started().command('keep') == "can't keep while recording"


def test_unknown_command_is_refused():
    s = Session()
    assert s.command('explode') is not None
    assert s.event_seq == 0


def test_task_rules():
    s = Session()
    assert s.set_task("  x  ") is None and s.task == "x"
    assert s.set_task("y" * (MAX_TASK_CHARS + 1)) is not None and s.task == "x"
    s.command('start')
    assert s.set_task("other") is not None and s.task == "x"


def all_calibrated():
    cal = {j: robot._derive(j, 2048) for j in range(5)}
    return make_arm([2048] * 5, cal)


def test_start_refusals():
    s = Session()
    assert s.command('start') == "no task set"
    s.set_task("t")
    assert s.command('start', lambda: "no recorder connected") == "no recorder connected"
    assert s.phase == 'idle' and s.episode == 0

    arm = make_arm([2048, 943, 3875, 1858, 2956], {j: robot._derive(j, 2048) for j in range(1, 5)})
    assert start_error(arm, [{'name': 'r'}], False) == "Base has no reading or zero"
    assert start_error(all_calibrated(), [], False) == "no recorder connected"
    assert start_error(all_calibrated(), [{'name': 'r'}], True) == "gripper not homed"
    assert start_error(all_calibrated(), [{'name': 'r'}], False) is None


def test_fumble_toggles_in_recording_and_resets_on_start():
    s = started()
    s.command('fumble')
    assert s.fumble is True
    s.command('discard')
    s.command('start')
    assert s.fumble is False and s.episode == 2


def test_a_slipped_base_sensor_blocks_a_new_demo_only():
    clients = [{'name': 'r'}]
    assert 'base sensor' in start_error(all_calibrated(), clients, False, slip={'moved': 8.0, 'at': 'x'})
    s = started()
    for cmd in ('done', 'held', 'keep'):  # one in progress still finishes
        assert s.command(cmd, lambda: "blocked") is None

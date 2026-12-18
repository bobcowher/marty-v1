"""core.speaker: marty's speaker volume, set without ever blocking the arm loop."""
from core.speaker import DEFAULT, Speaker


def make(tmp_path, applied=None, beeps=None, saved=None):
    path = tmp_path / 'speaker_volume'
    if saved is not None:
        path.write_text(f'{saved}\n')
    applied = [] if applied is None else applied
    beeps = [] if beeps is None else beeps
    sp = Speaker(path=str(path), apply=applied.append, beep=lambda: beeps.append(1),
                 start=lambda f: f())   # run the background work inline
    return sp, applied, beeps, path


def test_starts_at_the_saved_level_and_applies_it_without_a_beep(tmp_path):
    sp, applied, beeps, _ = make(tmp_path, saved=55)
    assert sp.level == 55 and applied == [55] and beeps == []


def test_starts_at_40_when_nothing_is_saved(tmp_path):
    sp, applied, _, _ = make(tmp_path)
    assert DEFAULT == 40 and sp.level == 40 and applied == [40]


def test_a_garbled_saved_level_falls_back_to_the_default(tmp_path):
    sp, _, _, _ = make(tmp_path, saved='loud')
    assert sp.level == DEFAULT


def test_set_applies_saves_and_beeps(tmp_path):
    sp, applied, beeps, path = make(tmp_path)
    assert sp.set(70) is None
    assert sp.level == 70 and applied[-1] == 70 and beeps == [1]
    assert path.read_text().strip() == '70'


def test_set_refuses_levels_outside_0_to_100(tmp_path):
    sp, applied, beeps, _ = make(tmp_path)
    for bad in (-1, 101, 40.5, '40', True, None):
        assert sp.set(bad) == 'volume must be a whole number 0-100'
    assert sp.level == 40 and applied == [40] and beeps == []


def test_set_never_waits_for_amixer(tmp_path):
    started = []
    sp = Speaker(path=str(tmp_path / 'v'), apply=lambda n: None, beep=lambda: None,
                 start=started.append)   # background work queued, never run
    assert sp.set(20) is None and sp.level == 20 and len(started) == 2   # startup + set

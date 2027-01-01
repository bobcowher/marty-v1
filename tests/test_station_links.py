"""Linked tasks: a task and the one that undoes it (station/links.py)."""
import json

import pytest

from station.links import TaskLinks

STACK, UNSTACK = "Stack the purple cube on the orange cube", "Take the purple cube off the orange cube"


@pytest.fixture
def links(tmp_path):
    return TaskLinks(str(tmp_path))


def test_a_link_works_both_ways_and_survives_a_restart(links, tmp_path):
    links.link(STACK, UNSTACK)
    again = TaskLinks(str(tmp_path))
    assert again.partner(STACK) == UNSTACK and again.partner(UNSTACK) == STACK


def test_tasks_match_by_folder_so_case_and_punctuation_do_not_matter(links):
    links.link(STACK, UNSTACK)
    assert links.partner("stack the purple cube on the orange cube.") == UNSTACK


def test_a_task_without_a_link_has_no_partner(links):
    assert links.partner(STACK) is None and links.partner('') is None


def test_linking_again_replaces_the_old_links_of_both(links):
    links.link(STACK, UNSTACK)
    links.link("a", "b")
    links.link(STACK, "a")
    assert links.partner(STACK) == "a" and links.partner("a") == STACK
    assert links.partner(UNSTACK) is None and links.partner("b") is None


def test_unlink_frees_both(links):
    links.link(STACK, UNSTACK)
    links.unlink(UNSTACK)
    assert links.partner(STACK) is None and links.partner(UNSTACK) is None


@pytest.mark.parametrize('a, b', [(STACK, STACK + '.'), (STACK, ' '), ('...', STACK), (STACK, 'x' * 201)])
def test_bad_links_are_refused_and_change_nothing(links, a, b):
    links.link(STACK, UNSTACK)
    with pytest.raises(ValueError):
        links.link(a, b)
    assert links.partner(STACK) == UNSTACK


def test_a_renamed_task_keeps_its_link(links):
    links.link(STACK, UNSTACK)
    links.rename('stack_the_purple_cube_on_the_orange_cube', "Put purple on orange")
    assert links.partner("Put purple on orange") == UNSTACK
    assert links.partner(UNSTACK) == "Put purple on orange"


def test_merging_into_a_linked_task_keeps_that_tasks_link(links):
    links.link(STACK, UNSTACK)
    links.link("old stack", "old unstack")
    links.rename('old_stack', STACK)
    assert links.partner(STACK) == UNSTACK and links.partner("old unstack") is None


def test_merging_a_task_into_its_own_partner_drops_the_link(links):
    links.link(STACK, UNSTACK)
    links.rename('take_the_purple_cube_off_the_orange_cube', STACK)
    assert links.partner(STACK) is None


def test_an_unreadable_file_is_an_error_and_is_not_overwritten(links, tmp_path):
    path = tmp_path / 'linked_tasks.json'
    path.write_text('{oops')
    for call in (lambda: links.partner(STACK), lambda: links.link(STACK, UNSTACK)):
        with pytest.raises(ValueError, match='linked_tasks.json'):
            call()
    assert path.read_text() == '{oops'


def test_the_file_is_plain_pairs(links, tmp_path):
    links.link(STACK, UNSTACK)
    assert json.loads((tmp_path / 'linked_tasks.json').read_text()) == [[STACK, UNSTACK]]

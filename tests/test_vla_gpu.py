import pytest

from vla_server.gpu import pick_gpu

LAB = "0, NVIDIA GeForce RTX 3060\n1, NVIDIA GeForce RTX 3090\n"  # lab's nvidia-smi, 2026-12-13


def test_pick_gpu_finds_the_3060_by_name():
    assert pick_gpu('3060', LAB) == 0


def test_pick_gpu_finds_the_3090():
    assert pick_gpu('3090', LAB) == 1


def test_pick_gpu_refuses_a_card_that_is_not_there():
    with pytest.raises(ValueError, match='3060.*3090'):
        pick_gpu('4090', LAB)

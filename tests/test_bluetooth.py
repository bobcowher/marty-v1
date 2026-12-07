import subprocess
import time

import pytest

from core.bluetooth import Bluetooth

MAC = 'AA:BB:CC:DD:EE:FF'
OTHER = '11:22:33:44:55:66'


class FakeRun:
    """Stands in for subprocess.run: records argv, answers from a table."""

    def __init__(self, answers=None, fail=(), timeout=()):
        self.calls = []
        self.answers = answers or {}
        self.fail = set(fail)
        self.timeout = set(timeout)

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        assert kw.get('timeout') and kw.get('capture_output') and kw.get('text')
        key = ' '.join(argv[1:])
        if argv[1] in self.timeout:
            raise subprocess.TimeoutExpired(argv, kw['timeout'])
        code = 1 if argv[1] in self.fail else 0
        return subprocess.CompletedProcess(argv, code, self.answers.get(key, ''), '')


DEVICES = {
    'devices': f'Device {MAC} 8BitDo Pro 2\nDevice {OTHER} Some Speaker\n',
    'devices Paired': f'Device {MAC} 8BitDo Pro 2\n',
    'devices Connected': '',
}


def test_devices_parses_and_merges_paired_and_connected():
    bt = Bluetooth(run=FakeRun(DEVICES))
    assert bt.devices() == [
        {'mac': MAC, 'name': '8BitDo Pro 2', 'paired': True, 'connected': False},
        {'mac': OTHER, 'name': 'Some Speaker', 'paired': False, 'connected': False},
    ]


def test_pair_runs_pair_trust_connect_and_stops_at_failure():
    run = FakeRun(fail={'trust'})
    steps = Bluetooth(run=run).pair(MAC.lower())
    assert [(s['step'], s['ok']) for s in steps] == [('pair', True), ('trust', False)]
    assert [c[1] for c in run.calls] == ['pair', 'trust']
    assert run.calls[0] == ['bluetoothctl', 'pair', MAC]


def test_pair_all_ok():
    steps = Bluetooth(run=FakeRun()).pair(MAC)
    assert [(s['step'], s['ok']) for s in steps] == [('pair', True), ('trust', True), ('connect', True)]


def test_timeout_is_a_failed_step():
    steps = Bluetooth(run=FakeRun(timeout={'pair'})).pair(MAC)
    assert steps[0]['step'] == 'pair' and steps[0]['ok'] is False and len(steps) == 1


@pytest.mark.parametrize('bad', ['aa:bb; rm -rf /', '', 'AA:BB:CC:DD:EE', 'AA:BB:CC:DD:EE:FF\n'])
def test_bad_mac_is_rejected_before_subprocess(bad):
    run = FakeRun()
    bt = Bluetooth(run=run)
    for method in (bt.pair, bt.connect, bt.forget):
        with pytest.raises(ValueError):
            method(bad)
    assert run.calls == []

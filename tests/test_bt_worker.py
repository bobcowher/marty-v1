import threading
import time

from core.bt_worker import BtWorker

MAC = 'AA:BB:CC:DD:EE:FF'


class FakeBluetooth:
    """Bluetooth whose pair blocks until released, so a job can be caught running."""

    def __init__(self):
        self.release = threading.Event()
        self.device_calls = 0
        self.scans = 0
        self.scanning = False

    def devices(self):
        self.device_calls += 1
        return [{'mac': MAC, 'name': 'pad', 'paired': False, 'connected': False}]

    def start_scan(self):
        self.scans += 1

    def pair(self, mac):
        self.release.wait(2)
        return [{'step': 'pair', 'ok': True, 'output': ''}]

    def connect(self, mac):
        return [{'step': 'connect', 'ok': False, 'output': 'no'}]

    def forget(self, mac):
        return [{'step': 'remove', 'ok': True, 'output': ''}]


def wait_until(cond, timeout=2):
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_request_runs_job_on_a_thread_and_snapshot_reports_it():
    bt = FakeBluetooth()
    w = BtWorker(bt)
    start = time.monotonic()
    r = w.request('pair', MAC.lower())
    assert r['ok'] and time.monotonic() - start < 0.5   # returned before the pair finished
    assert w.snapshot()['busy'] == 'pair'
    bt.release.set()
    wait_until(lambda: w.snapshot()['busy'] is None)
    last = w.snapshot()['last']
    assert last == {'job': r['job'], 'action': 'pair', 'mac': MAC, 'ok': True,
                    'steps': [{'step': 'pair', 'ok': True, 'output': ''}]}


def test_second_job_while_busy_is_refused():
    bt = FakeBluetooth()
    w = BtWorker(bt)
    assert w.request('pair', MAC)['ok']
    r = w.request('forget', MAC)
    assert not r['ok'] and r['error'].startswith('busy')
    bt.release.set()


def test_bad_mac_and_unknown_action_are_refused():
    w = BtWorker(FakeBluetooth())
    assert not w.request('pair', 'not-a-mac')['ok']
    assert not w.request('explode', MAC)['ok']
    assert w.snapshot()['busy'] is None


def test_failed_steps_make_the_job_not_ok():
    w = BtWorker(FakeBluetooth())
    w.request('connect', MAC)
    wait_until(lambda: w.snapshot()['last'] is not None)
    assert w.snapshot()['last']['ok'] is False


def test_scan_starts_a_scan_and_reports_scanning():
    bt = FakeBluetooth()
    w = BtWorker(bt)
    assert w.request('scan', None)['ok']
    bt.scanning = True
    assert bt.scans == 1 and w.snapshot()['scanning'] is True


def test_snapshot_never_blocks_and_refreshes_stale_devices():
    bt = FakeBluetooth()
    t = [100.0]
    w = BtWorker(bt, clock=lambda: t[0])
    first = w.snapshot()
    assert first['devices'] == []              # nothing cached yet; refresh kicked off
    wait_until(lambda: w.snapshot()['devices'])
    calls = bt.device_calls
    w.snapshot()
    time.sleep(0.05)
    assert bt.device_calls == calls            # fresh: no refresh
    t[0] += 2.0
    w.snapshot()
    wait_until(lambda: bt.device_calls > calls)

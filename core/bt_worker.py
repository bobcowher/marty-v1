"""Bluetooth for main.py: every bluetoothctl call runs on a worker thread.

main.py's loop answers bt commands from whoever is connected (the station) and must
never wait on BlueZ: a pair can take 20 s. request() starts a job and returns at once;
snapshot() returns what is known now (devices, scanning, the running job, the last
result) and, if the device list is stale, refreshes it in the background.
"""
import threading
import time

from core.bluetooth import checked

DEVICES_MAX_AGE_S = 1.5
JOBS = ('pair', 'connect', 'forget')


class BtWorker:

    def __init__(self, bluetooth, clock=time.monotonic):
        self.bt = bluetooth
        self.clock = clock
        self._lock = threading.Lock()
        self._busy = None          # action of the running job
        self._job = 0
        self._last = None
        self._devices = []
        self._devices_at = None    # clock() of the last refresh; None = never
        self._refreshing = False

    def request(self, action, mac):
        """Start a job: {'ok': True, 'job': n}, or {'ok': False, 'error': ...}."""
        if action == 'scan':
            self.bt.start_scan()
            return {'ok': True, 'job': None}
        if action not in JOBS:
            return {'ok': False, 'error': f"unknown bluetooth action: {action!r}"}
        try:
            mac = checked(mac)
        except ValueError as e:
            return {'ok': False, 'error': str(e)}
        with self._lock:
            if self._busy is not None:
                return {'ok': False, 'error': f"busy: {self._busy} still running"}
            self._busy = action
            self._job += 1
            job = self._job
        threading.Thread(target=self._run, args=(job, action, mac), daemon=True).start()
        return {'ok': True, 'job': job}

    def _run(self, job, action, mac):
        try:
            steps = getattr(self.bt, action)(mac)
        except Exception as e:  # never leave the worker stuck busy
            steps = [{'step': action, 'ok': False, 'output': str(e)}]
        devices = self.bt.devices()
        with self._lock:
            self._last = {'job': job, 'action': action, 'mac': mac,
                          'ok': all(s['ok'] for s in steps), 'steps': steps}
            self._devices, self._devices_at = devices, self.clock()
            self._busy = None

    def snapshot(self):
        """Never blocks; kicks off a device refresh when the list is stale."""
        with self._lock:
            stale = self._devices_at is None or self.clock() - self._devices_at > DEVICES_MAX_AGE_S
            if stale and not self._refreshing:
                self._refreshing = True
                threading.Thread(target=self._refresh, daemon=True).start()
            return {'devices': list(self._devices), 'scanning': bool(self.bt.scanning),
                    'busy': self._busy, 'last': self._last}

    def _refresh(self):
        try:
            devices = self.bt.devices()
        except Exception:
            devices = None
        with self._lock:
            if devices is not None:
                self._devices = devices
            self._devices_at = self.clock()
            self._refreshing = False

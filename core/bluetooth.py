"""Pair gamepads by driving bluetoothctl (BlueZ).

Runs on core.bt_worker.BtWorker's threads, never main.py's loop: Bluetooth calls take seconds and must
not stall the arm loop. main.py picks up a newly connected pad by itself (hot-plug).
A MAC is checked against MAC_RE before it reaches a subprocess.
"""
import re
import subprocess
import threading

MAC_RE = re.compile(r'([0-9A-F]{2}:){5}[0-9A-F]{2}')
TIMEOUT_S = 20
SCAN_S = 15
DEVICE_LINE = re.compile(r'^Device (\S+) (.*)$')


def checked(mac):
    mac = str(mac).upper()
    if not MAC_RE.fullmatch(mac):
        raise ValueError(f"not a Bluetooth address: {mac!r}")
    return mac


class Bluetooth:

    def __init__(self, run=subprocess.run):
        self._run = run
        self._lock = threading.Lock()
        self.scanning = False

    def _ctl(self, *args):
        """One bluetoothctl step: {'step', 'ok', 'output'}."""
        try:
            r = self._run(['bluetoothctl', *args], capture_output=True, text=True, timeout=TIMEOUT_S)
            return {'step': args[0], 'ok': r.returncode == 0, 'output': (r.stdout + r.stderr).strip()[-500:]}
        except subprocess.TimeoutExpired:
            return {'step': args[0], 'ok': False, 'output': f"timed out after {TIMEOUT_S} s"}
        except OSError as e:  # bluetoothctl missing
            return {'step': args[0], 'ok': False, 'output': str(e)}

    def start_scan(self, seconds=SCAN_S):
        """Look for devices in the background for `seconds`; a no-op while one runs."""
        with self._lock:
            if self.scanning:
                return
            self.scanning = True

        def scan():
            try:
                self._run(['bluetoothctl', '--timeout', str(seconds), 'scan', 'on'],
                          capture_output=True, text=True, timeout=seconds + TIMEOUT_S)
            except (subprocess.TimeoutExpired, OSError):
                pass
            finally:
                self.scanning = False

        threading.Thread(target=scan, daemon=True).start()

    def _listed(self, *args):
        r = self._ctl('devices', *args)
        found = {}
        for line in r['output'].splitlines() if r['ok'] else []:
            m = DEVICE_LINE.match(line.strip())
            if m and MAC_RE.fullmatch(m.group(1)):
                found[m.group(1)] = m.group(2)
        return found

    def devices(self):
        everything = self._listed()
        paired, connected = self._listed('Paired'), self._listed('Connected')
        return [{'mac': mac, 'name': name, 'paired': mac in paired, 'connected': mac in connected}
                for mac, name in everything.items()]

    def pair(self, mac):
        """pair, trust, connect; stops at the first step that fails."""
        mac = checked(mac)
        steps = []
        for step in ('pair', 'trust', 'connect'):
            steps.append(self._ctl(step, mac))
            if not steps[-1]['ok']:
                break
        return steps

    def connect(self, mac):
        return [self._ctl('connect', checked(mac))]

    def forget(self, mac):
        return [self._ctl('remove', checked(mac))]

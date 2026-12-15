"""New models arrive by themselves: every completed Beekeeper run's checkpoint is copied into
the server's checkpoint folder as <run_ref>.pth (what marty-v1-vla's download.sh does by hand).

Beekeeper keeps each run's files to itself, so until 2026-12-15 a finished run only showed up
in the RUN tab if somebody copied it over. Nothing is loaded here, only listed for picking.
"""
import json
import os
import shutil
import time
import urllib.error
import urllib.request

EVERY_S = 60.0
BEEKEEPER = 'http://127.0.0.1:5000'
PROJECT = 'marty-v1-vla'
MODEL_FILE = 'checkpoints/smolvlm2.pth'   # what training saves, in every run


def fetch_new(url, project, folder, timeout_s=30.0):
    """Copy completed runs' models that aren't in folder yet; returns the new file names.
    Oldest first, so the newest run is also the newest file (the RUN tab lists by time)."""
    api = f'{url}/api/v1/projects/{project}/runs'
    with urllib.request.urlopen(api, timeout=timeout_s) as r:
        runs = json.load(r)['data']['runs']
    new = []
    for run in sorted(runs, key=lambda run: run['run_id']):
        name = f"{run['run_ref']}.pth"
        path = os.path.join(folder, name)
        if run['status'] != 'completed' or os.path.exists(path):
            continue
        part = path + '.part'   # not .pth: a half-copied model is never listed
        try:
            with urllib.request.urlopen(f"{api}/{run['run_id']}/files/{MODEL_FILE}", timeout=timeout_s) as r, \
                    open(part, 'wb') as f:
                shutil.copyfileobj(r, f)
                wanted = int(r.headers['Content-Length'])
        except urllib.error.HTTPError as e:
            if e.code == 404:   # a run that saved no model
                continue
            raise
        if os.path.getsize(part) != wanted:
            raise OSError(f'{name}: got {os.path.getsize(part)} of {wanted} bytes')
        os.replace(part, path)
        print(f'MODELS: {name} arrived from Beekeeper', flush=True)
        new.append(name)
    return new


def fetch_loop(url, project, folder, every_s=EVERY_S, sleep=time.sleep, rounds=None, log=print):
    """fetch_new forever; a Beekeeper that's down is said once, and retried every round."""
    os.makedirs(folder, exist_ok=True)
    said = None
    n = 0
    while rounds is None or n < rounds:
        try:
            fetch_new(url, project, folder)
            said = None
        except (OSError, ValueError, KeyError, TypeError) as e:
            if str(e) != said:
                said = str(e)
                log(f'MODELS: no new models from {url}: {e}')
        n += 1
        sleep(every_s)

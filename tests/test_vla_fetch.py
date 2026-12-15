"""vla_server.fetch: finished Beekeeper runs' models land in the server's checkpoint folder."""
import http.server
import json
import threading

import pytest

from vla_server.fetch import fetch_loop, fetch_new

RUNS = [{'run_id': 17, 'run_ref': 'marty-v1-vla-17', 'status': 'completed'},
        {'run_id': 18, 'run_ref': 'marty-v1-vla-18', 'status': 'running'},
        {'run_id': 8, 'run_ref': 'marty-v1-vla-8', 'status': 'crashed'},
        {'run_id': 15, 'run_ref': 'marty-v1-vla-15', 'status': 'completed'}]


@pytest.fixture
def beekeeper():
    """Beekeeper's API: the run list and each run's files. .short cuts downloads off halfway."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            srv.asked.append(self.path)
            base = '/api/v1/projects/marty-v1-vla/runs'
            if self.path == base:
                body = json.dumps({'data': {'runs': RUNS}}).encode()
            elif self.path.endswith('/files/checkpoints/smolvlm2.pth') and f"/{srv.missing}/" not in self.path:
                body = b'weights of ' + self.path.split('/')[6].encode()
            else:
                return self.send_error(404)
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body[:4] if srv.short and 'files' in self.path else body)

        def log_message(self, *args):
            pass
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    srv.asked, srv.missing, srv.short = [], None, False
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.url = f'http://127.0.0.1:{srv.server_port}'
    yield srv
    srv.shutdown()


def test_completed_runs_are_fetched_oldest_first_and_only_once(beekeeper, tmp_path):
    # oldest first: the RUN tab lists by file time, so the newest run ends up on top
    assert fetch_new(beekeeper.url, 'marty-v1-vla', tmp_path) == ['marty-v1-vla-15.pth', 'marty-v1-vla-17.pth']
    assert (tmp_path / 'marty-v1-vla-17.pth').read_bytes() == b'weights of 17'
    beekeeper.asked.clear()
    assert fetch_new(beekeeper.url, 'marty-v1-vla', tmp_path) == []
    assert len(beekeeper.asked) == 1         # just the run list


def test_a_cut_off_download_never_looks_like_a_model(beekeeper, tmp_path):
    beekeeper.short = True
    with pytest.raises(OSError):
        fetch_new(beekeeper.url, 'marty-v1-vla', tmp_path)
    assert not list(tmp_path.glob('*.pth'))
    beekeeper.short = False
    assert len(fetch_new(beekeeper.url, 'marty-v1-vla', tmp_path)) == 2


def test_a_run_without_a_model_does_not_block_the_others(beekeeper, tmp_path):
    beekeeper.missing = '17'
    assert fetch_new(beekeeper.url, 'marty-v1-vla', tmp_path) == ['marty-v1-vla-15.pth']


def test_the_loop_survives_beekeeper_being_down_and_says_so_once(tmp_path):
    log = []
    fetch_loop('http://127.0.0.1:9', 'marty-v1-vla', tmp_path, sleep=lambda s: None, rounds=3, log=log.append)
    assert len(log) == 1 and 'MODELS' in log[0]

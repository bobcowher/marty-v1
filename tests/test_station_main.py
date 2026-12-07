from pygame_controllers import State

from station.__main__ import make_station
from test_station_app import FakeMarty


class NoPad:
    name = None
    quit_requested = False

    def read(self):
        return State(connected=False)

    def pressed(self, name):
        return False

    def clear_presses(self):
        pass

    def buzz(self, *a, **kw):
        pass


def test_station_starts_without_a_pad(tmp_path):
    marty = FakeMarty()
    app, loop = make_station(marty, NoPad(), root=str(tmp_path))
    client = app.test_client()
    assert client.get('/').status_code == 200
    marty.push({'pad': {'connected': True, 'name': 'Logitech Dual Action'}})
    body = client.get('/api/state').get_json()
    assert body['robot_pad']['connected'] and body['pad'] == {'connected': False, 'name': None}


def test_station_stats_read_the_recording_root(tmp_path):
    (tmp_path / 'open_the_drawer').mkdir()      # a task folder with no shards yet
    app, _ = make_station(FakeMarty(), NoPad(), root=str(tmp_path))
    body = app.test_client().get('/api/stats').get_json()
    assert body['total']['demos'] == 0 and body['tasks'] == []

from vla_server.checkin import checkin_loop


def test_checkin_sends_every_2s_with_its_host():
    sent, sleeps = [], []

    def send(lab, msg, timeout_s=2.0):
        sent.append((lab, msg))
        return {'ok': True}
    checkin_loop('lab.local:5570', 'marty.local', send=send, sleep=sleeps.append, rounds=3,
                 log=lambda *a: None)
    assert sent == [('lab.local:5570', {'kind': 'checkin', 'host': 'marty.local'})] * 3
    assert sleeps == [2.0] * 3


def test_checkin_logs_only_when_lab_comes_or_goes():
    replies = iter([{'ok': True}, {'ok': False, 'error': 'lab not answering'},
                    {'ok': False, 'error': 'lab not answering'}, {'ok': True}, {'ok': True}])
    lines = []
    checkin_loop('lab.local:5570', 'marty.local', send=lambda lab, msg, timeout_s=2.0: next(replies),
                 sleep=lambda s: None, rounds=5, log=lines.append)
    assert len(lines) == 3   # reached, lost, reached again
    assert 'lab not answering' in lines[1]


def test_without_a_host_it_sends_its_address_on_the_route_to_lab():
    # lab can't resolve marty.local (no mDNS there, 2026-12-13), so marty sends an IP,
    # worked out each round: a new DHCP lease after a reboot still checks in right.
    sent = []
    addresses = iter(['192.168.1.41', '192.168.1.57'])
    checkin_loop('lab.local:5570', None, send=lambda lab, msg, timeout_s=2.0: sent.append(msg) or {'ok': True},
                 sleep=lambda s: None, rounds=2, log=lambda *a: None, address=lambda lab: next(addresses))
    assert [m['host'] for m in sent] == ['192.168.1.41', '192.168.1.57']


def test_no_route_to_lab_is_retried_not_fatal():
    def no_route(lab):
        raise OSError('Name or service not known')
    lines = []
    checkin_loop('lab.local:5570', None, send=lambda *a, **k: {'ok': True}, sleep=lambda s: None,
                 rounds=3, log=lines.append, address=no_route)
    assert len(lines) == 1 and 'no route to lab' in lines[0]


def test_address_toward_gives_an_ip():
    from vla_server.checkin import address_toward
    assert address_toward('127.0.0.1:5570') == '127.0.0.1'


def test_checkin_skips_rounds_while_marty_is_down():
    # The station checks in for marty: silence while marty is quiet is how lab learns it's gone
    sent, ups = [], iter([False, False, True])
    checkin_loop('lab.local:5570', '192.168.1.30', send=lambda lab, msg, timeout_s=2.0: sent.append(msg) or {'ok': True},
                 sleep=lambda s: None, rounds=3, log=lambda *a: None, up=lambda: next(ups))
    assert sent == [{'kind': 'checkin', 'host': '192.168.1.30'}]

#!/usr/bin/env python3
"""After a few wrong passwords in a row the same address waits before it may try again (login_throttle.py)"""

import pytest
from flask import url_for

from changedetectionio import login_throttle


# Addresses out on the internet are written here as 44.1.2.x: the ranges set aside for examples (203.0.113.x
# and the like) count as private ones.
class _Request:
    def __init__(self, remote_addr, headers=None, environ=None):
        self.remote_addr = remote_addr
        self.headers = headers or {}
        self.environ = environ or {}


@pytest.fixture
def throttle(monkeypatch):
    """Switched on (conftest.py has it off), the request guard off, and a clock the test moves"""
    monkeypatch.setenv('LOGIN_FLOOD_PROTECTION', 'on')
    monkeypatch.setenv('FLASKAPI_GUARD_ENABLED', 'false')
    clock = {'now': 1000.0}
    monkeypatch.setattr(login_throttle.time, 'monotonic', lambda: clock['now'])
    login_throttle.forget()
    yield clock
    login_throttle.forget()


def test_a_few_free_tries_then_the_wait(throttle):
    key = '44.1.2.7'
    for _ in range(login_throttle.FREE_ATTEMPTS - 1):
        login_throttle.record_failure(key)
        assert login_throttle.seconds_left(key) == 0
    login_throttle.record_failure(key)
    assert login_throttle.seconds_left(key) == login_throttle.WAIT_SECONDS
    # Another address is not held up
    assert login_throttle.seconds_left('44.1.2.8') == 0

    throttle['now'] += 3.5
    assert login_throttle.seconds_left(key) == 7
    throttle['now'] += 6.5
    assert login_throttle.seconds_left(key) == 0
    # The run goes on: the next wrong one waits again straight away
    login_throttle.record_failure(key)
    assert login_throttle.seconds_left(key) == login_throttle.WAIT_SECONDS

    # Left alone for long enough, it starts from nothing
    throttle['now'] += login_throttle.FORGET_AFTER_SECONDS
    assert login_throttle.seconds_left(key) == 0
    assert key not in login_throttle._failures
    login_throttle.record_failure(key)
    assert login_throttle.seconds_left(key) == 0


def test_what_a_request_is_counted_under(throttle):
    assert login_throttle.client_key(_Request('44.1.2.7')) == '44.1.2.7'
    assert login_throttle.client_key(_Request('::ffff:44.1.2.7')) == '44.1.2.7'
    # An IPv6 address is its /64, whatever the rest of it says
    a = login_throttle.client_key(_Request('2001:db8:1:2:aaaa:bbbb:cccc:dddd'))
    assert a == '2001:db8:1:2::/64'
    assert login_throttle.client_key(_Request('2001:db8:1:2::1')) == a
    assert login_throttle.client_key(_Request('2001:db8:1:3::1')) != a
    assert login_throttle.client_key(_Request('fe80::1%eth0')) == 'fe80::/64'
    # No address or nonsense: not counted
    assert login_throttle.client_key(_Request(None)) is None
    assert login_throttle.client_key(_Request('not-an-address')) is None
    # Local and private addresses count like any other
    assert login_throttle.client_key(_Request('127.0.0.1')) == '127.0.0.1'
    assert login_throttle.client_key(_Request('192.168.1.20')) == '192.168.1.20'


def test_unannounced_reverse_proxy_is_not_counted(throttle):
    """Every visitor would have the proxy's address: one could keep all of them out"""
    forwarded = {'X-Forwarded-For': '198.51.100.9'}
    assert login_throttle.client_key(_Request('127.0.0.1', headers=forwarded)) is None
    assert login_throttle.client_key(_Request('172.18.0.1', headers=forwarded)) is None
    # The header from an address out on the internet changes nothing: it is no way round the wait
    assert login_throttle.client_key(_Request('44.1.2.7', headers=forwarded)) == '44.1.2.7'
    # Announced (USE_X_SETTINGS): the address is the visitor's own by now
    taken_in = {'werkzeug.proxy_fix.orig': {}}
    assert login_throttle.client_key(_Request('192.168.1.20', headers=forwarded, environ=taken_in)) == '192.168.1.20'


def test_memory_is_bounded(throttle, monkeypatch):
    monkeypatch.setattr(login_throttle, 'MAX_REMEMBERED', 50)
    for n in range(500):
        throttle['now'] += 0.01
        login_throttle.record_failure(f'10.0.{n // 250}.{n % 250}')
        assert len(login_throttle._failures) <= 50
    # The most recent are the ones kept
    assert '10.0.1.249' in login_throttle._failures


def test_switched_off_and_with_the_guard(throttle, monkeypatch):
    for off in ('off', 'false', '0', 'no'):
        monkeypatch.setenv('LOGIN_FLOOD_PROTECTION', off)
        assert login_throttle.client_key(_Request('44.1.2.7')) is None, off
    for on in ('on', 'true', '1', 'not-a-setting'):
        monkeypatch.setenv('LOGIN_FLOOD_PROTECTION', on)
        assert login_throttle.client_key(_Request('44.1.2.7')), on
    # On when nothing is set
    monkeypatch.delenv('LOGIN_FLOOD_PROTECTION')
    assert login_throttle.client_key(_Request('44.1.2.7'))

    monkeypatch.setenv('FLASKAPI_GUARD_ENABLED', 'true')
    assert login_throttle.client_key(_Request('44.1.2.7')) is None

    # Nothing counted without a key
    login_throttle.record_failure(None)
    assert login_throttle.seconds_left(None) == 0 and not login_throttle._failures


def test_login_form_waits(client, live_server, measure_memory_usage, datastore_path, throttle):
    from changedetectionio.forms import SaltyPasswordField
    application = live_server.app.config['DATASTORE'].data['settings']['application']
    application['password'] = SaltyPasswordField.build_password(None, 'the-right-one')

    try:
        # Nothing typed does not count
        for _ in range(login_throttle.FREE_ATTEMPTS + 2):
            client.post(url_for("login"), data={'password': ''})
        assert not login_throttle._failures

        for _ in range(login_throttle.FREE_ATTEMPTS):
            res = client.post(url_for("login"), data={'password': 'wrong'}, follow_redirects=True)
            assert b'Incorrect password' in res.data

        # Now refused without looking at the password, the right one included
        res = client.post(url_for("login"), data={'password': 'wrong'}, follow_redirects=True)
        assert b'Sorry, come back in at least 10 seconds' in res.data
        assert b'Incorrect password' not in res.data
        throttle['now'] += 4
        res = client.post(url_for("login"), data={'password': 'the-right-one'}, follow_redirects=True)
        assert b'Sorry, come back in at least 6 seconds' in res.data
        res = client.get(url_for("watchlist.index"))
        assert res.status_code == 302 and '/login' in res.location

        # Trying during the wait did not make it longer
        throttle['now'] += 6
        res = client.post(url_for("login"), data={'password': 'the-right-one'})
        assert res.status_code == 302 and '/login' not in res.location
        assert not login_throttle._failures
    finally:
        application.pop('password', None)


def test_a_typo_then_the_right_password(client, live_server, measure_memory_usage, datastore_path, throttle):
    from changedetectionio.forms import SaltyPasswordField
    application = live_server.app.config['DATASTORE'].data['settings']['application']
    application['password'] = SaltyPasswordField.build_password(None, 'the-right-one')
    try:
        res = client.post(url_for("login"), data={'password': 'the-right-on'}, follow_redirects=True)
        assert b'Incorrect password' in res.data
        res = client.post(url_for("login"), data={'password': 'the-right-one'})
        assert res.status_code == 302 and '/login' not in res.location
    finally:
        application.pop('password', None)

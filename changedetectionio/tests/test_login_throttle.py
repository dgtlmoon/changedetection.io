#!/usr/bin/env python3
"""After a wrong password the same address waits before it may try again (login_throttle.py)"""

import pytest
from flask import url_for

from changedetectionio import login_throttle


@pytest.fixture
def throttle(monkeypatch):
    """Switched on (conftest.py has it off), the request guard off, and a clock the test moves"""
    monkeypatch.setenv('LOGIN_RETRY_WAIT_SECONDS', '10')
    monkeypatch.setenv('FLASKAPI_GUARD_ENABLED', 'false')
    clock = {'now': 1000.0}
    monkeypatch.setattr(login_throttle.time, 'monotonic', lambda: clock['now'])
    login_throttle.forget()
    yield clock
    login_throttle.forget()


def test_wait_after_failure(throttle):
    assert login_throttle.seconds_left('10.0.0.1') == 0
    login_throttle.record_failure('10.0.0.1')
    assert login_throttle.seconds_left('10.0.0.1') == 10
    # Another address is not held up
    assert login_throttle.seconds_left('10.0.0.2') == 0
    throttle['now'] += 3.5
    assert login_throttle.seconds_left('10.0.0.1') == 7
    throttle['now'] += 6.5
    assert login_throttle.seconds_left('10.0.0.1') == 0
    # And is forgotten
    assert '10.0.0.1' not in login_throttle._last_failure


def test_memory_is_bounded(throttle, monkeypatch):
    monkeypatch.setattr(login_throttle, 'MAX_REMEMBERED', 50)
    for n in range(500):
        login_throttle.record_failure(f'10.0.{n // 250}.{n % 250}')
        assert len(login_throttle._last_failure) <= 50
    # Those whose wait is over are dropped when the next one fails
    throttle['now'] += 11
    login_throttle.record_failure('10.9.9.9')
    assert list(login_throttle._last_failure) == ['10.9.9.9']


def test_off_by_setting_and_with_the_guard(throttle, monkeypatch):
    monkeypatch.setenv('LOGIN_RETRY_WAIT_SECONDS', '0')
    login_throttle.record_failure('10.0.0.1')
    assert login_throttle.seconds_left('10.0.0.1') == 0 and not login_throttle._last_failure

    monkeypatch.setenv('LOGIN_RETRY_WAIT_SECONDS', '10')
    monkeypatch.setenv('FLASKAPI_GUARD_ENABLED', 'true')
    login_throttle.record_failure('10.0.0.1')
    assert login_throttle.seconds_left('10.0.0.1') == 0 and not login_throttle._last_failure

    # Not a number: the default
    monkeypatch.setenv('LOGIN_RETRY_WAIT_SECONDS', 'soon')
    assert login_throttle.wait_seconds() == login_throttle.DEFAULT_WAIT_SECONDS


def test_login_form_waits(client, live_server, measure_memory_usage, datastore_path, throttle):
    from changedetectionio.forms import SaltyPasswordField
    application = live_server.app.config['DATASTORE'].data['settings']['application']
    application['password'] = SaltyPasswordField.build_password(None, 'the-right-one')

    try:
        res = client.post(url_for("login"), data={'password': 'wrong'}, follow_redirects=True)
        assert b'Incorrect password' in res.data

        # Straight away again: refused without looking at the password, the right one included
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
        assert not login_throttle._last_failure
    finally:
        application.pop('password', None)

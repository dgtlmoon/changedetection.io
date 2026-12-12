#!/usr/bin/env python3
"""Settings > "Log out all sessions": every browser that is logged in has to log in again, the password stays.
The dialog lists the browsers there are (login_sessions.py), without their address or user agent."""
import json
import os

from flask import g, url_for

from changedetectionio import login_sessions

SETTINGS_FORM = {
    "requests-time_between_check-minutes": 180,
    "application-fetch_backend": "html_requests",
}
FIREFOX_LINUX = 'Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0'
SAFARI_IPHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1'


def _forget_cached_user():
    # One app context stays open for the whole test and Flask-Login caches the user it loaded there
    g.pop('_login_user', None)


def _login(c, password, user_agent):
    _forget_cached_user()
    res = c.post(url_for("login"), data={"password": password}, headers={'User-Agent': user_agent}, follow_redirects=True)
    assert b"/logout" in res.data


def _settings(c, user_agent=FIREFOX_LINUX):
    _forget_cached_user()
    return c.get(url_for("settings.settings_page"), headers={'User-Agent': user_agent})


def test_describe_user_agent():
    assert login_sessions.describe_user_agent(FIREFOX_LINUX) == ('Firefox · Linux', False)
    assert login_sessions.describe_user_agent(SAFARI_IPHONE) == ('Safari · iPhone', True)
    assert login_sessions.describe_user_agent('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
                                              'Chrome/140.0.0.0 Safari/537.36 Edg/140.0.0.0') == ('Edge · Windows', False)
    assert login_sessions.describe_user_agent('') == ('', False)
    assert login_sessions.describe_user_agent(None) == ('', False)


def test_log_out_all_sessions(app, client, live_server, measure_memory_usage, datastore_path):
    admin = app.test_client(use_cookies=True)
    phone = app.test_client(use_cookies=True)

    # No password: nobody is logged in, nothing to log out
    res = _settings(admin)
    assert res.status_code == 200 and b'id="log-out-all-sessions"' not in res.data

    _forget_cached_user()
    res = admin.post(url_for("settings.settings_page"), data=dict(SETTINGS_FORM, **{"application-password": "the-password"}), follow_redirects=True)
    assert b"Password protection enabled." in res.data
    _login(admin, "the-password", FIREFOX_LINUX)
    _login(phone, "the-password", SAFARI_IPHONE)
    assert _settings(phone, SAFARI_IPHONE).status_code == 200

    res = _settings(admin)
    page = res.get_data(as_text=True)
    assert 'id="log-out-all-sessions"' in page and 'Log out all sessions (2)' in page
    assert 'Firefox · Linux' in page and 'Safari · iPhone' in page
    assert page.count('This browser') == 1

    # What is kept: what the browser is and when, neither its address nor its user agent
    with open(os.path.join(datastore_path, login_sessions.FILENAME)) as f:
        stored = json.load(f)
    assert len(stored['sessions']) == 2
    for entry in stored['sessions'].values():
        assert set(entry) == {'device', 'mobile', 'since', 'last_seen'}
    assert 'Mozilla' not in json.dumps(stored) and '127.0.0.1' not in json.dumps(stored)

    # A "remember me" cookie alone is a login too
    remember_token = phone.get_cookie("remember_token").value

    # Only as a POST
    _forget_cached_user()
    assert admin.get(url_for("settings.log_out_all_sessions")).status_code in (404, 405)
    assert _settings(phone, SAFARI_IPHONE).status_code == 200
    _forget_cached_user()
    res = admin.post(url_for("settings.log_out_all_sessions"), follow_redirects=True)
    assert b"All sessions were logged out." in res.data

    assert _settings(admin).status_code == 302, "The one who asked is logged out too"
    assert _settings(phone, SAFARI_IPHONE).status_code == 302
    remembered = app.test_client(use_cookies=True)
    remembered.set_cookie("remember_token", remember_token)
    assert _settings(remembered).status_code == 302, "A remember_token from before does not log in"
    with open(os.path.join(datastore_path, login_sessions.FILENAME)) as f:
        assert json.load(f)['sessions'] == {}

    # The password is the same, and logging in again starts the list again
    _login(admin, "the-password", FIREFOX_LINUX)
    assert 'Log out all sessions (1)' in _settings(admin).get_data(as_text=True)

    # Logging out is leaving the list
    _login(phone, "the-password", SAFARI_IPHONE)
    assert 'Log out all sessions (2)' in _settings(admin).get_data(as_text=True)
    _forget_cached_user()
    phone.post(url_for("logout"), headers={'User-Agent': SAFARI_IPHONE})
    assert 'Log out all sessions (1)' in _settings(admin).get_data(as_text=True)

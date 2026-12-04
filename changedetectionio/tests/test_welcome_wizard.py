#!/usr/bin/env python3
"""First-run setup pages (welcome_wizard): only a brand-new install sees them, and it sees nothing else
until they are done."""

import pytest
from flask import url_for

from changedetectionio import welcome_wizard


@pytest.fixture(autouse=True)
def no_skins_installed(monkeypatch):
    """The theme step is only there when a skin is installed, and one can be (a package in this environment).
    These tests are of the steps every install has; the theme step has test_welcome_wizard_theme.py."""
    from changedetectionio import skins
    monkeypatch.setattr(skins, 'available_skins', lambda: [])


def _forget_cached_login():
    """Only a matter of these tests: the client fixture keeps one app context open, and in it flask_login
    remembers who the last request was from. A real request starts with nothing remembered."""
    from flask import g
    g.pop('_login_user', None)


def _pending(live_server, value=True):
    application = live_server.app.config['DATASTORE'].data['settings']['application']
    if value:
        application[welcome_wizard.PENDING_KEY] = True
    else:
        application.pop(welcome_wizard.PENDING_KEY, None)
    return application


def test_existing_install_never_sees_it(client, live_server, measure_memory_usage, datastore_path):
    """No key in the settings means set up long ago: the app as it always was"""
    application = live_server.app.config['DATASTORE'].data['settings']['application']
    assert welcome_wizard.PENDING_KEY not in application

    assert client.get(url_for("watchlist.index")).status_code == 200
    res = client.get(url_for("welcome_wizard.step", step='password'))
    assert res.status_code == 302 and res.location.endswith(url_for("watchlist.index"))
    # Nor can its password step be used to set a password from outside
    res = client.post(url_for("welcome_wizard.step", step='password'), data={'password': 'abcdefg123!'})
    assert res.status_code == 302
    assert not application.get('password')


def test_password_rule():
    assert welcome_wizard.password_problem('') and welcome_wizard.password_problem(None)
    assert welcome_wizard.password_problem('abc12')            # too short
    assert welcome_wizard.password_problem('abcdefghijkl')     # letters only
    assert welcome_wizard.password_problem('1234567890')       # no letter
    assert welcome_wizard.password_problem('abcdefgh    ')     # spaces are not a number or symbol
    assert welcome_wizard.password_problem('abcdefg1') is None
    assert welcome_wizard.password_problem('correct horse-battery') is None
    assert welcome_wizard.password_problem('пароль2024') is None
    for _ in range(50):
        generated = welcome_wizard.generate_password()
        assert len(generated) == welcome_wizard.GENERATED_LENGTH
        assert welcome_wizard.password_problem(generated) is None


def test_new_install_goes_through_setup(client, live_server, measure_memory_usage, datastore_path):
    application = _pending(live_server)

    # Every page of the app leads to the setup pages
    for page in (url_for("watchlist.index"), url_for("settings.settings_page"), url_for("imports.import_page")):
        res = client.get(page)
        assert res.status_code == 302 and '/setup' in res.location, page
    # A page of its own, with none of the app's navigation around it
    res = client.get(url_for("welcome_wizard.step", step='welcome'))
    assert res.status_code == 200
    assert b'setup-card' in res.data and b'action-sidebar' not in res.data
    # Its stylesheet and script are served, and so is the API
    assert client.get(url_for("welcome_wizard.static", filename='welcome-wizard.js')).status_code == 200
    assert client.get(url_for("static_content", group='styles', filename='styles.css')).status_code == 200
    assert client.get(url_for("createwatch"), headers={'x-api-key': application.get('api_access_token')}).status_code == 200

    # Nothing after the password step without a password, and no way round it
    res = client.get(url_for("welcome_wizard.step", step='timezone'))
    assert res.status_code == 302 and res.location.endswith(url_for("welcome_wizard.step", step='password'))
    res = client.post(url_for("welcome_wizard.step", step='done'))
    assert res.status_code == 302 and res.location.endswith(url_for("welcome_wizard.step", step='password'))
    assert application.get(welcome_wizard.PENDING_KEY)

    # The password page says it can be removed again, and can suggest one without any script
    res = client.get(url_for("welcome_wizard.step", step='password'))
    # ("Settings" is the word with its cogwheel, wherever these pages name it)
    assert b'Remove password in <span class="setup-settings">' in res.data and b'Settings</span> after setup.' in res.data
    assert b'type="password"' in res.data
    res = client.get(url_for("welcome_wizard.step", step='password', generate=1))
    assert b'type="text"' in res.data

    # A weak one is refused, with the reason
    for weak in ('short1!', 'onlyletters', '1234567890'):
        res = client.post(url_for("welcome_wizard.step", step='password'), data={'password': weak})
        assert res.status_code == 200 and b'setup-error' in res.data, weak
        assert not application.get('password')

    res = client.post(url_for("welcome_wizard.step", step='password'), data={'password': 'a-Good-passw0rd'})
    assert res.status_code == 302 and res.location.endswith(url_for("welcome_wizard.step", step='timezone'))
    assert application.get('password')
    stored = application['password']

    # Whoever set it carries on logged in; it is not asked for, or changed, a second time
    res = client.get(url_for("welcome_wizard.step", step='password'))
    assert res.status_code == 200 and b'name="password"' not in res.data
    client.post(url_for("welcome_wizard.step", step='password'), data={'password': 'another-passw0rd'})
    assert application['password'] == stored

    # Timezone: a name that is not one is refused, a real one is saved
    res = client.post(url_for("welcome_wizard.step", step='timezone'), data={'timezone': 'Mars/Olympus_Mons'})
    assert res.status_code == 200 and b'setup-error' in res.data
    res = client.post(url_for("welcome_wizard.step", step='timezone'), data={'timezone': 'Europe/Prague'})
    assert res.status_code == 302 and res.location.endswith(url_for("welcome_wizard.step", step='notifications'))
    assert application.get('scheduler_timezone_default') == 'Europe/Prague'

    # A word about notifications, with the name of the section and its bell
    res = client.get(url_for("welcome_wizard.step", step='notifications'))
    assert res.status_code == 200 and b'<span class="setup-settings">' in res.data and b'Notifications</span>' in res.data
    res = client.post(url_for("welcome_wizard.step", step='notifications'))
    assert res.status_code == 302 and res.location.endswith(url_for("welcome_wizard.step", step='done'))

    # Done: the app is the app again
    assert client.get(url_for("welcome_wizard.step", step='done')).status_code == 200
    res = client.post(url_for("welcome_wizard.step", step='done'))
    assert res.status_code == 302 and '/setup' not in res.location
    assert welcome_wizard.PENDING_KEY not in application
    assert client.get(url_for("watchlist.index")).status_code == 200
    res = client.get(url_for("welcome_wizard.index"))
    assert res.status_code == 302 and '/setup' not in res.location

    # The password that was set is the one that logs in
    client.post(url_for("logout"))
    _forget_cached_login()
    res = client.get(url_for("watchlist.index"))
    assert res.status_code == 302 and '/login' in res.location
    res = client.post(url_for("login"), data={'password': 'a-Good-passw0rd'}, follow_redirects=True)
    assert res.status_code == 200 and b'Incorrect password' not in res.data
    assert client.get(url_for("watchlist.index")).status_code == 200


def test_somebody_else_cannot_carry_on_the_setup(client, live_server, measure_memory_usage, datastore_path):
    """Once the password is set, the rest of the setup is behind it"""
    _pending(live_server)
    client.post(url_for("welcome_wizard.step", step='password'), data={'password': 'a-Good-passw0rd'})

    stranger = live_server.app.test_client()
    for step in ('welcome', 'password', 'timezone', 'notifications', 'done'):
        _forget_cached_login()
        res = stranger.get(url_for("welcome_wizard.step", step=step))
        assert res.status_code == 302 and '/login' in res.location, step
    _forget_cached_login()
    res = stranger.post(url_for("welcome_wizard.step", step='done'))
    assert res.status_code == 302 and '/login' in res.location
    assert live_server.app.config['DATASTORE'].data['settings']['application'].get(welcome_wizard.PENDING_KEY)


def test_password_from_the_environment_has_no_password_step(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    application = _pending(live_server)
    from changedetectionio.forms import SaltyPasswordField
    monkeypatch.setenv('SALTED_PASS', SaltyPasswordField.build_password(None, 'from-the-env1'))

    # The login comes first
    res = client.get(url_for("watchlist.index"))
    assert res.status_code == 302 and '/login' in res.location
    client.post(url_for("login"), data={'password': 'from-the-env1'})

    res = client.get(url_for("watchlist.index"))
    assert res.status_code == 302 and '/setup' in res.location
    res = client.get(url_for("welcome_wizard.step", step='password'))
    assert res.status_code == 302 and res.location.endswith(url_for("welcome_wizard.step", step='welcome'))
    res = client.post(url_for("welcome_wizard.step", step='welcome'))
    assert res.location.endswith(url_for("welcome_wizard.step", step='timezone'))
    assert client.get(url_for("welcome_wizard.step", step='timezone')).status_code == 200
    assert not application.get('password')


def test_switched_off_by_the_environment(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    _pending(live_server)
    monkeypatch.setenv('DISABLE_WELCOME_WIZARD', 'true')
    assert client.get(url_for("watchlist.index")).status_code == 200
    res = client.get(url_for("welcome_wizard.step", step='password'))
    assert res.status_code == 302 and '/setup' not in res.location


def test_only_a_new_interactive_install_is_marked(tmp_path):
    """The store marks a datastore it has just created, when it is the kind that gets the example watches"""
    from changedetectionio import store

    fresh = tmp_path / 'fresh'
    fresh.mkdir()
    datastore = store.ChangeDetectionStore(datastore_path=str(fresh), include_default_watches=True)
    try:
        assert datastore.data['settings']['application'].get(welcome_wizard.PENDING_KEY) is True
    finally:
        datastore.stop_thread = True

    batch = tmp_path / 'batch'
    batch.mkdir()
    datastore = store.ChangeDetectionStore(datastore_path=str(batch), include_default_watches=False)
    try:
        assert welcome_wizard.PENDING_KEY not in datastore.data['settings']['application']
    finally:
        datastore.stop_thread = True


def test_where_it_ends(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    """With a browser that can show a page (screenshots) the last step leads to the add-watch page, without one
    to the watch list"""
    from changedetectionio.blueprint.add_watch_ui import browser_config
    monkeypatch.setenv('SALTED_PASS', '')

    for has_browser, expected in ((True, url_for('add_watch_ui.add_watch_ui_index')), (False, url_for('watchlist.index'))):
        application = _pending(live_server)
        application['password'] = 'set'
        monkeypatch.setattr(browser_config, 'has_visual_browser', lambda datastore, v=has_browser: v)
        live_server.app.config['LOGIN_DISABLED'] = True
        try:
            res = client.post(url_for("welcome_wizard.step", step='done'))
        finally:
            live_server.app.config['LOGIN_DISABLED'] = False
            application.pop('password', None)
        assert res.status_code == 302 and res.location.endswith(expected), has_browser
        assert welcome_wizard.PENDING_KEY not in application

#!/usr/bin/env python3

import re
from html import unescape
from urllib.parse import parse_qs, urlsplit

from flask import url_for


def test_toggle_returns_to_the_toggled_row(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))

    # Without JavaScript (or without a Socket.IO connection) the pause and mute buttons
    # submit the form, so the redirect must bring the browser back to the same row
    for op, attribute in (('pause', 'paused'), ('mute', 'notification_muted')):
        res = client.post(url_for('watchlist.toggle', op=op, uuid=uuid))
        assert res.status_code == 302
        assert res.headers['Location'].endswith(f'#{uuid}')
        assert datastore.data['watching'][uuid].get(attribute) is True

    # The row exists with that id, so the anchor has something to scroll to
    res = client.get(url_for('watchlist.index'))
    assert f'id="{uuid}"'.encode() in res.data


def test_toggle_unknown_watch_has_no_anchor(client, live_server, measure_memory_usage, datastore_path):
    res = client.post(url_for('watchlist.toggle', op='pause', uuid='does-not-exist'))
    assert res.status_code == 302
    assert '#' not in res.headers['Location']


def test_toggle_get_is_side_effect_free(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    base_url = url_for('test_endpoint', _external=True)

    for paused in (False, True):
        uuid = datastore.add_watch(url=f'{base_url}?paused={paused}', extras={'paused': paused})
        toggle_url = url_for('watchlist.toggle', op='pause', uuid=uuid)

        for _ in range(2):
            res = client.get(toggle_url)
            assert res.status_code == 200
            assert bool(datastore.data['watching'][uuid].get('paused')) is paused


def test_toggle_head_is_side_effect_free(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    base_url = url_for('test_endpoint', _external=True)

    for paused in (False, True):
        uuid = datastore.add_watch(url=f'{base_url}?head_paused={paused}', extras={'paused': paused})
        toggle_url = url_for('watchlist.toggle', op='pause', uuid=uuid)

        res = client.head(toggle_url)
        assert res.status_code == 200
        assert res.data == b''
        assert bool(datastore.data['watching'][uuid].get('paused')) is paused


def test_toggle_get_invalid_parameters_redirect_without_changes(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))

    res = client.get(url_for('watchlist.toggle', op='pause', uuid='does-not-exist'), follow_redirects=True)
    assert res.status_code == 200
    assert b'Watch not found' in res.data

    res = client.get(url_for('watchlist.toggle', uuid=uuid), follow_redirects=True)
    assert res.status_code == 200
    assert b'Invalid toggle request' in res.data

    res = client.get(url_for('watchlist.toggle', op='mute', uuid=uuid), follow_redirects=True)
    assert res.status_code == 200
    assert b'Invalid toggle request' in res.data

    watch = datastore.data['watching'][uuid]
    assert not watch.get('paused')
    assert not watch.get('notification_muted')


def test_root_legacy_toggle_url_does_not_redirect_or_mutate(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))

    res = client.get(f'/?op=pause&uuid={uuid}&tag=')

    assert res.status_code == 200
    assert res.request.path == '/'
    assert not datastore.data['watching'][uuid].get('paused')


def test_toggle_get_renders_csrf_post_form_without_store(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))

    toggle_url = url_for('watchlist.toggle', op='pause', uuid=uuid, tag='group-uuid')
    res = client.get(toggle_url)

    assert res.status_code == 200
    assert 'no-store' in res.headers.get('Cache-Control', '')

    page = res.data.decode()
    form_match = re.search(r'<form[^>]*id="watch-toggle-form"[^>]*>', page)
    assert form_match
    form_tag = form_match.group(0)
    assert 'method="POST"' in form_tag

    action_match = re.search(r'action="([^"]+)"', form_tag)
    assert action_match
    assert unescape(action_match.group(1)) == toggle_url

    assert re.search(r'<input[^>]*type="hidden"[^>]*name="csrf_token"[^>]*value="[^"]+"', page)
    assert re.search(r'<button[^>]*type="submit"', page)
    assert 'Pause checks' in page
    assert "getElementById('watch-toggle-form')" not in page
    assert 'form.submit()' not in page

    no_tag_url = url_for('watchlist.toggle', op='pause', uuid=uuid)
    page = client.get(no_tag_url).data.decode()
    form_tag = re.search(r'<form[^>]*id="watch-toggle-form"[^>]*>', page).group(0)
    action = re.search(r'action="([^"]+)"', form_tag).group(1)
    assert unescape(action) == no_tag_url
    assert 'tag=' not in unescape(action)

    datastore.data['watching'][uuid]['paused'] = True
    page = client.get(toggle_url).data.decode()
    assert 'UnPause checks' in page


def test_toggle_bookmark_login_redirect_preserves_query(client, live_server, measure_memory_usage, datastore_path):
    from changedetectionio.forms import SaltyPasswordField

    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))
    toggle_url = url_for('watchlist.toggle', op='pause', uuid=uuid, tag='group-uuid')

    application = datastore.data['settings']['application']
    application['password'] = SaltyPasswordField.build_password(None, 'the-right-one')
    try:
        res = client.get(toggle_url)
        assert res.status_code == 302
        location = urlsplit(res.headers['Location'])
        assert location.path == '/login'
        assert parse_qs(location.query).get('redirect') == [toggle_url]

        res = client.post(
            url_for('login'),
            data={'password': 'the-right-one', 'redirect': toggle_url},
        )
        assert res.status_code == 302
        assert res.headers['Location'] == toggle_url

        res = client.get(toggle_url)
        assert res.status_code == 200
        assert b'id="watch-toggle-form"' in res.data
        assert not datastore.data['watching'][uuid].get('paused')
    finally:
        application['password'] = False


def test_toggle_post_requires_valid_csrf_token_and_preserves_navigation(client, live_server, measure_memory_usage, datastore_path):
    app = client.application
    datastore = app.config.get('DATASTORE')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))
    toggle_url = url_for('watchlist.toggle', op='pause', uuid=uuid, tag='group-uuid')

    original_csrf = app.config.get('WTF_CSRF_ENABLED')
    app.config['WTF_CSRF_ENABLED'] = True
    try:
        res = client.post(toggle_url)
        assert res.status_code in (400, 403)
        assert not datastore.data['watching'][uuid].get('paused')

        res = client.post(toggle_url, data={'csrf_token': 'not-a-valid-token'})
        assert res.status_code in (400, 403)
        assert not datastore.data['watching'][uuid].get('paused')

        page = client.get(toggle_url)
        assert page.status_code == 200
        token_match = re.search(r'name="csrf_token" value="([^"]+)"', page.data.decode())
        assert token_match
        csrf_token = token_match.group(1)

        res = client.post(toggle_url, data={'csrf_token': csrf_token})
        assert res.status_code == 302
        redirect = urlsplit(res.headers['Location'])
        assert parse_qs(redirect.query).get('tag') == ['group-uuid']
        assert redirect.fragment == uuid
        assert datastore.data['watching'][uuid].get('paused') is True

        res = client.post(toggle_url, data={'csrf_token': csrf_token})
        assert res.status_code == 302
        redirect = urlsplit(res.headers['Location'])
        assert parse_qs(redirect.query).get('tag') == ['group-uuid']
        assert redirect.fragment == uuid
        assert datastore.data['watching'][uuid].get('paused') is False
    finally:
        app.config['WTF_CSRF_ENABLED'] = original_csrf

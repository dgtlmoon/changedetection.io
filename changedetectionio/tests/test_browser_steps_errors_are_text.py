#!/usr/bin/env python3
"""An error of the Browser Steps routes is text, never a page: what was asked for can be in it, and as text/html
that would be markup (and script) in the application's own origin."""
from flask import url_for

from .util import delete_all_watches

MARKUP = "<script>document.title='not-text'</script>"


def test_browser_steps_errors_are_plain_text(client, live_server, measure_memory_usage, datastore_path):
    # A watch that is not there: refused before a browser is started
    res = client.post(url_for('browser_steps.browsersteps_start_session', uuid=MARKUP))
    assert res.status_code == 404
    assert res.mimetype == 'text/plain'
    assert MARKUP.encode() not in res.data

    res = client.post(url_for('browser_steps.browsersteps_start_session'))
    assert res.status_code == 500 and res.mimetype == 'text/plain'

    # A watch that is there and a browser that can't be started: the error itself comes back, as text
    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))
    res = client.post(url_for('browser_steps.browsersteps_start_session', uuid=uuid))
    assert res.status_code == 401
    assert res.mimetype == 'text/plain'

    for route in ('browser_steps.browsersteps_ui_update', 'browser_steps.browser_steps_fetch_screenshot_image'):
        res = client.open(url_for(route, uuid=uuid, browsersteps_session_id=MARKUP, step_n=1, type='before'),
                          method='POST' if 'ui_update' in route else 'GET')
        assert res.status_code >= 400, route
        assert res.mimetype == 'text/plain', route

    delete_all_watches(client)

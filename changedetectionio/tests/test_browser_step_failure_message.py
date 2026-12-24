#!/usr/bin/env python3
"""What a watch says when one of its browser steps could not run"""

import pytest
from flask import url_for

from .util import delete_all_watches, wait_for_all_checks


def _playwright_timeout():
    from playwright._impl._helper import parse_error
    # Made the way Playwright makes it from the browser's answer, that is what gives it its .name
    return parse_error({'name': 'TimeoutError', 'message': 'Timeout 10000ms exceeded.', 'stack': ''}, 'Call log: waiting for locator')


@pytest.mark.parametrize('make_error, expected, not_expected', [
    # What the check of a step's "Goto URL" raises. It has no .name like the errors of Playwright have, the watch
    # said "Worker error: 'ValueError' object has no attribute 'name'"
    (lambda: ValueError("That address is not allowed"), "That address is not allowed", "Could not find the target"),
    # An error without any text
    (lambda: ValueError(), "Browser step at position 2 could not run", "Could not find the target"),
    (_playwright_timeout, "Could not find the target.", "Call log"),
])
def test_failed_browser_step_says_why(client, live_server, measure_memory_usage, datastore_path, monkeypatch,
                                      make_error, expected, not_expected):
    from changedetectionio.content_fetchers import requests as requests_fetcher
    from changedetectionio.content_fetchers.exceptions import BrowserStepsStepException

    async def step_two_fails(self, *args, **kwargs):
        raise BrowserStepsStepException(step_n=2, original_e=make_error())

    # No browser needed, how the worker handles it is the same for every fetcher
    monkeypatch.setattr(requests_fetcher.fetcher, 'run', step_two_fails)

    datastore = live_server.app.config['DATASTORE']
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'fetch_backend': 'html_requests'})
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    watch = datastore.data['watching'][uuid]
    assert watch['last_error'].startswith("Browser step at position 2 could not run")
    assert expected in watch['last_error']
    assert not_expected not in watch['last_error']
    # The step is marked in the editor
    assert watch['browser_steps_last_error_step'] == 2

    delete_all_watches(client)

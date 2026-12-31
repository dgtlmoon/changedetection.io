#!/usr/bin/env python3
"""A watch's fetch_backend can name something that isn't a fetcher. A name that happens to be a module of
changedetectionio.content_fetchers ('playwright', 'requests', ...) is not a class to call: the check used to die
with "TypeError: 'module' object is not callable" in the worker. It gets the default fetcher now, like every other
name that doesn't exist."""

from flask import url_for

from changedetectionio import content_fetchers
from changedetectionio.content_fetchers import resolve_content_fetcher
from .util import delete_all_watches, set_original_response, wait_for_all_checks


def test_watch_fetch_backend_that_is_a_module_name_uses_the_default_fetcher(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    set_original_response(datastore_path=datastore_path)
    datastore.data['settings']['application']['fetch_backend'] = 'html_requests'

    try:
        # Modules and a function of changedetectionio.content_fetchers, and a fetcher whose plugin is no longer installed
        for name in ('playwright', 'requests', 'strtobool', 'html_plugin_that_was_uninstalled'):
            uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'fetch_backend': name})
            watch = datastore.data['watching'][uuid]

            fetcher_class, _, _ = resolve_content_fetcher(watch, datastore)
            assert fetcher_class is content_fetchers.html_requests, f"'{name}' resolved to {fetcher_class!r}"

            client.post(url_for("ui.form_watch_checknow", uuid=uuid), follow_redirects=True)
            wait_for_all_checks(client)
            assert not watch.get('last_error'), f"{name}: {watch.get('last_error')}"
            assert watch.history_n == 1, name
    finally:
        delete_all_watches(client)

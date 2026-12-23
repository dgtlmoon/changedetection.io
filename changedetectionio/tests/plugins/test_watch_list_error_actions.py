#!/usr/bin/env python3
"""Plugins can offer links next to a watch's error in the watch list with the watch_list_error_actions hook."""
import re

import pytest
from flask import url_for

from changedetectionio.pluggy_interface import hookimpl, plugin_manager
from changedetectionio.tests.util import delete_all_watches, wait_for_all_checks


class _ErrorActionsPlugin:
    seen = []

    @hookimpl
    def watch_list_error_actions(self, watch, datastore, last_error):
        self.seen.append(last_error)
        if '403' in last_error:
            return {'label': 'Use <the> other fetcher', 'endpoint': 'ui.ui_edit.edit_page', 'endpoint_args': {'uuid': watch.get('uuid')},
                    'title': 'A fetcher that is not blocked', 'icon': {'filename': 'other.svg', 'group': 'plugin', 'alt': 'Other'}}
        if 'timeout' in last_error:
            return [{'label': 'Status page', 'url': 'https://status.example.com/'}, {'label': 'No such endpoint', 'endpoint': 'nope.nothing'},
                    {'no': 'label'}]
        return None


@pytest.fixture
def error_actions_plugin():
    plugin = _ErrorActionsPlugin()
    plugin.seen.clear()
    plugin_manager.register(plugin, name='test_watch_list_error_actions')
    yield plugin
    plugin_manager.unregister(name='test_watch_list_error_actions')


def _add_watch_with_error(client, error):
    client.post(url_for("ui.ui_views.form_quick_watch_add"),
                data={"url": url_for('test_endpoint', _external=True), "tags": '', "paused": "y"}, follow_redirects=True)
    # A new watch is checked straight away, and that check clears the error: let it finish first
    wait_for_all_checks(client)
    datastore = client.application.config.get('DATASTORE')
    uuid = next(iter(datastore.data['watching']))
    datastore.data['watching'][uuid]['last_error'] = error
    return uuid


def test_link_before_the_proxies_link_of_a_403(client, live_server, measure_memory_usage, datastore_path, error_actions_plugin):
    uuid = _add_watch_with_error(client, '403 (Access denied) received')
    try:
        html = client.get(url_for('watchlist.index')).get_data(as_text=True)
        edit_url = url_for('ui.ui_edit.edit_page', uuid=uuid)
        assert ('403 (Access denied) received - <img class="watch-error-action-icon" src="/static/plugin/other.svg" alt="Other"'
                ' style="height: 1em; vertical-align: text-bottom;"> '
                f'<a class="watch-error-action" href="{edit_url}" title="A fetcher that is not blocked">Use &lt;the&gt; other fetcher</a>'
                ', or <a href="') in html
        assert re.search(r'Try adding external proxies/locations</a>\s*<', html), "the link is the end of the error"
        assert error_actions_plugin.seen[-1] == '403 (Access denied) received', "asked with the error as it is stored"
    finally:
        delete_all_watches(client)


def test_link_on_another_error_and_bad_entries_skipped(client, live_server, measure_memory_usage, datastore_path, error_actions_plugin):
    _add_watch_with_error(client, 'Connection timeout')
    try:
        html = client.get(url_for('watchlist.index')).get_data(as_text=True)
        assert ('Connection timeout - <a class="watch-error-action" href="https://status.example.com/" title="Status page">Status page</a>'
                in html)
        assert 'No such endpoint' not in html and 'proxies' not in html.split('Connection timeout')[1].split('</div>')[0]
    finally:
        delete_all_watches(client)


def test_errors_are_unchanged_without_an_offer(client, live_server, measure_memory_usage, datastore_path, error_actions_plugin):
    _add_watch_with_error(client, 'Something else')
    try:
        html = client.get(url_for('watchlist.index')).get_data(as_text=True)
        assert 'Something else' in html and 'watch-error-action' not in html
    finally:
        delete_all_watches(client)


def test_403_is_unchanged_without_plugins(client, live_server, measure_memory_usage, datastore_path):
    uuid = _add_watch_with_error(client, '403 (Access denied) received')
    try:
        html = client.get(url_for('watchlist.index')).get_data(as_text=True)
        settings_url = url_for('settings.settings_page', uuid=uuid)
        assert f'403 (Access denied) received - <a href="{settings_url}">Try adding external proxies/locations</a>' in html
        assert re.search(r'Try adding external proxies/locations</a>\s*<', html), "the link is the end of the error"
    finally:
        delete_all_watches(client)

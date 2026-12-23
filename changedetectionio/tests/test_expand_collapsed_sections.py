#!/usr/bin/env python3
"""The "Expand collapsed sections" UI option (#5081): the sections of settings that an edit page keeps closed start
open with it. Help texts stay closed."""
from bs4 import BeautifulSoup
from flask import url_for

from .test_example_api_key_header_plugin import api_key_header_plugin  # noqa: F401 (a fixture)

# One field of each block that "Show advanced options" shows on the Request tab, the last one is the plugin's
ADVANCED_OPTIONS = ['webdriver_js_execute_code', 'method', 'headers', 'ignore_status_codes', 'plugin_request_settings_shown']


def _page(client, url):
    res = client.get(url)
    assert res.status_code == 200, url
    return BeautifulSoup(res.data, 'html.parser')


def _open(page):
    """The <summary> of every <details> of the page that is open"""
    return sorted(details.summary.get_text(strip=True) for details in page.find_all('details') if details.has_attr('open'))


def _closed(page):
    return sorted(details.summary.get_text(strip=True) for details in page.find_all('details') if not details.has_attr('open'))


def _hidden(page, name):
    """Whether a field starts inside something hidden. Not counted: the fields of the other fetch method, which
    vis.js shows and hides by the method that is chosen."""
    field = page.select_one(f'[name="{name}"]')
    return any('display: none' in parent.get('style', '') and not parent.has_attr('data-visible-for') for parent in field.parents)


def test_expand_collapsed_sections(client, live_server, measure_memory_usage, datastore_path, api_key_header_plugin):  # noqa: F811
    datastore = client.application.config.get('DATASTORE')
    assert datastore.data['settings']['application']['ui']['expand_collapsed_sections'] is False, "off unless switched on"
    watch = url_for('ui.ui_edit.edit_page', uuid=datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True}))
    group = url_for('tags.form_tag_edit', uuid=datastore.add_tag('Shops'))
    notifications = url_for('settings.notifications.apprise')

    try:
        # Off: all of them closed, and the Request tab's advanced options wait for "Show advanced options"
        for url in (watch, group, notifications):
            assert _open(_page(client, url)) == [], url
        page = _page(client, watch)
        assert [_hidden(page, name) for name in ADVANCED_OPTIONS] == [True] * 5
        assert len(page.select('.advanced-options')) == 5
        assert len(page.select('.show-advanced')) == 2, "One for each fetch method"

        # On, from Settings
        res = client.post(
            url_for('settings.settings_page'),
            data={
                'application-ui-expand_collapsed_sections': 'y',
                'application-empty_pages_are_a_change': '',
                'requests-time_between_check-minutes': 180,
                'application-fetch_backend': 'html_requests',
            },
            follow_redirects=True,
        )
        assert b'Settings updated' in res.data
        assert datastore.data['settings']['application']['ui']['expand_collapsed_sections'] is True
        assert _page(client, url_for('settings.settings_page')).select_one('#application-ui-expand_collapsed_sections').has_attr('checked')

        page = _page(client, watch)
        assert _open(page) == ['Customise notifications', 'Extra Page Title and Link options']
        assert [_hidden(page, name) for name in ADVANCED_OPTIONS] == [False] * 5
        # vis.js hides what has this class whenever a radio button is used, and nothing would show it again
        assert not page.select('.advanced-options') and not page.select('.show-advanced')
        # Help, and what the "Add a notification service" form keeps closed, are as they were
        assert _closed(page) == ['List all', 'Options', 'Show advanced help and tips', 'Show token/placeholders']
        assert 'display: none' in page.select_one('#advanced-help-selectors')['style']

        assert _open(_page(client, group)) == ['Customise notifications']
        assert _open(_page(client, notifications)) == ['Customise notifications', 'Where to send errors?']
    finally:
        datastore.data['settings']['application']['ui']['expand_collapsed_sections'] = False
        datastore.data['settings']['application']['tags'].clear()
        for uuid in list(datastore.data['watching']):
            datastore.delete(uuid)


def test_a_datastore_from_before_the_option(client, live_server, measure_memory_usage, datastore_path):
    """Settings saved by an older version have no such key: the stored 'ui' settings replace the default ones as a
    whole when they are loaded. That reads as off."""
    datastore = client.application.config.get('DATASTORE')
    ui = datastore.data['settings']['application']['ui']
    del ui['expand_collapsed_sections']
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True})

    try:
        page = _page(client, url_for('ui.ui_edit.edit_page', uuid=uuid))
        assert _open(page) == [] and len(page.select('.show-advanced')) == 2
        assert not _page(client, url_for('settings.settings_page')).select_one('#application-ui-expand_collapsed_sections').has_attr('checked')
    finally:
        ui['expand_collapsed_sections'] = False
        datastore.delete(uuid)

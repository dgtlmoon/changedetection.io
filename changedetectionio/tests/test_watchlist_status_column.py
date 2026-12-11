#!/usr/bin/env python3
"""The watch list's Status column (`watchlist_status_column` UI setting): there unless switched off."""

import re

from flask import url_for

from changedetectionio.realtime.socket_server import render_watch_list_row

STATES = ('checking', 'queued', 'paused', 'error', 'changed', 'same')


def _add_watch(client):
    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))
    return datastore, uuid


def test_status_column_is_on_by_default_and_off_takes_it_away(client, live_server, measure_memory_usage):
    """An install that never touched the setting has the column (the default look's own file says so), and
    "Off" in Settings takes it away: from the page and from the rows sent to open pages."""
    datastore, uuid = _add_watch(client)
    ui = datastore.data['settings']['application']['ui']
    assert ui.get('watchlist_status_column', '') == ''
    try:
        res = client.get(url_for("watchlist.index"))
        assert b'<th scope="col" class="col-watch-state">' in res.data
        assert b'watch-state--' in res.data
        assert 'col-watch-state' in render_watch_list_row(datastore.data['watching'][uuid], datastore)

        ui['watchlist_status_column'] = 'off'
        res = client.get(url_for("watchlist.index"))
        assert b'col-watch-state' not in res.data
        assert b'watch-state--' not in res.data
        assert 'col-watch-state' not in render_watch_list_row(datastore.data['watching'][uuid], datastore)
    finally:
        ui['watchlist_status_column'] = ''


def test_status_column_on(client, live_server, measure_memory_usage):
    """Switched on: a header, and in each row a cell holding every state for the row's classes to choose from."""
    datastore, uuid = _add_watch(client)
    datastore.data['settings']['application']['ui']['watchlist_status_column'] = 'on'
    try:
        page = client.get(url_for("watchlist.index")).data.decode()
        assert '<th scope="col" class="col-watch-state">Status</th>' in page
        assert page.count('<td class="col-watch-state"') == 1
        for state in STATES:
            assert f'watch-state watch-state--{state}' in page

        # The row sent to open pages after a check is the same row
        row = render_watch_list_row(datastore.data['watching'][uuid], datastore)
        assert row.count('<td class="col-watch-state"') == 1
        for state in STATES:
            assert f'watch-state watch-state--{state}' in row

        # The classes that choose the state are the row's own
        datastore.data['watching'][uuid]['paused'] = True
        page = client.get(url_for("watchlist.index")).data.decode()
        row_classes = re.search(rf'<tr id="{uuid}"[^>]*class="([^"]*)"', page).group(1).split()
        assert 'paused' in row_classes
    finally:
        datastore.data['settings']['application']['ui']['watchlist_status_column'] = ''


def test_status_column_with_no_watches_spans_the_table(client, live_server, measure_memory_usage):
    """The 'nothing configured yet' row is as wide as the table with the extra column."""
    datastore = client.application.config.get('DATASTORE')
    with_column = client.get(url_for("watchlist.index")).data.decode()
    datastore.data['settings']['application']['ui']['watchlist_status_column'] = 'off'
    try:
        without = client.get(url_for("watchlist.index")).data.decode()
    finally:
        datastore.data['settings']['application']['ui']['watchlist_status_column'] = ''
    assert '<td colspan="7"' in without
    assert '<td colspan="8"' in with_column


def test_status_column_is_saved_from_settings(client, live_server, measure_memory_usage):
    datastore, uuid = _add_watch(client)
    res = client.get(url_for("settings.settings_page"))
    assert b'name="application-ui-watchlist_status_column"' in res.data

    res = client.post(
        url_for("settings.settings_page"),
        data={
            "application-ui-watchlist_status_column": "on",
            "application-empty_pages_are_a_change": "",
            "requests-time_between_check-minutes": 180,
            "application-fetch_backend": "html_requests",
        },
        follow_redirects=True,
    )
    assert b"Settings updated." in res.data
    try:
        assert datastore.data['settings']['application']['ui']['watchlist_status_column'] == 'on'
        assert b'col-watch-state' in client.get(url_for("watchlist.index")).data
    finally:
        datastore.data['settings']['application']['ui']['watchlist_status_column'] = ''

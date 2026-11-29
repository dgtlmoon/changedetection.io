#!/usr/bin/env python3
"""The watch list can be filtered by the browser (fetch method) a watch is fetched with."""

from bs4 import BeautifulSoup
from flask import url_for

from .util import delete_all_watches


def _page(client, **args):
    soup = BeautifulSoup(client.get(url_for('watchlist.index', **args)).data, 'html.parser')
    return soup, {tr['data-watch-uuid'] for tr in soup.select('tr[data-watch-uuid]')}


def test_filter_by_browser(client, live_server, measure_memory_usage, datastore_path):
    datastore = live_server.app.config['DATASTORE']
    datastore.data['settings']['application']['fetch_backend'] = 'html_requests'
    url = url_for('test_endpoint', _external=True)
    plain = datastore.add_watch(url=url + '?plain', extras={'paused': True, 'fetch_backend': 'html_requests'})
    on_default = datastore.add_watch(url=url + '?default', extras={'paused': True, 'fetch_backend': 'system'})

    # One browser in use: nothing to choose between
    soup, rows = _page(client)
    assert rows == {plain, on_default}
    assert not soup.select('#filter-by-browser')

    chrome = datastore.add_watch(url=url + '?chrome', extras={'paused': True, 'fetch_backend': 'html_webdriver'})
    soup, rows = _page(client)
    assert rows == {plain, on_default, chrome}
    options = soup.select('#filter-by-browser option')
    assert options[0].has_attr('selected') and 'browser=' not in options[0]['value']
    by_browser = {o['value'].split('browser=')[1].split('&')[0]: o for o in options[1:]}
    assert set(by_browser) == {'html_requests', 'html_webdriver'}
    # A watch left on the system default counts as the browser that is
    assert by_browser['html_requests'].get_text(strip=True).endswith('(2)')
    assert by_browser['html_webdriver'].get_text(strip=True).endswith('(1)')

    soup, rows = _page(client, browser='html_webdriver')
    assert rows == {chrome}
    assert soup.select_one('#filter-by-browser option[selected]')['value'] == by_browser['html_webdriver']['value']
    # The other browsers are still offered with their own count, to switch to
    assert len(soup.select('#filter-by-browser option')) == 3

    _, rows = _page(client, browser='html_requests')
    assert rows == {plain, on_default}

    # "Select all matching" and the bulk actions go by the same filter
    assert set(client.get(url_for('watchlist.uuids', browser='html_webdriver')).json['uuids']) == {chrome}
    delete_all_watches(client)

#!/usr/bin/env python3
"""The watch list and the API's list of watches with many watches: one page of rows is put in order and rendered,
and what is the same for every watch (the proxies, the groups' settings) is not read again for each of them."""

import json
import os

from bs4 import BeautifulSoup
from flask import url_for

from .util import delete_all_watches


def _rows(client, **args):
    res = client.get(url_for('watchlist.index', **args))
    assert res.status_code == 200
    soup = BeautifulSoup(res.data, 'html.parser')
    return [tr['data-watch-uuid'] for tr in soup.select('tr[data-watch-uuid]')], res.data.decode()


def test_each_page_has_its_rows_in_the_order_of_the_whole_list(client, live_server, measure_memory_usage, datastore_path):
    datastore = live_server.app.config['DATASTORE']
    datastore.data['settings']['application']['pager_size'] = 2
    url = url_for('test_endpoint', _external=True)
    by_title = {title: datastore.add_watch(url=f"{url}?{title}", extras={'paused': True, 'title': title, 'last_checked': 10})
                for title in ('cherry', 'apple', 'Elder', 'banana', 'date')}
    in_order = [by_title[t] for t in ('apple', 'banana', 'cherry', 'date', 'Elder')]

    # (order=desc is A to Z in this list, as it always was)
    assert _rows(client, sort='label', order='desc')[0] == in_order[0:2]
    assert _rows(client, sort='label', order='desc', page=2)[0] == in_order[2:4]
    assert _rows(client, sort='label', order='desc', page=3)[0] == in_order[4:]
    assert _rows(client, sort='label', order='asc', page=1)[0] == in_order[::-1][0:2]
    assert _rows(client, sort='label', order='asc', page=3)[0] == in_order[::-1][4:]

    # A page after the last one: no rows, and not the "nothing here yet, add a watch" row either
    rows, html = _rows(client, sort='label', order='desc', page=9)
    assert rows == []
    assert 'No web page change detection watches configured' not in html

    # A pinned one is first on the first page, the others follow in order
    datastore.data['watching'][by_title['date']]['pinned'] = True
    assert _rows(client, sort='label', order='desc')[0] == [by_title['date'], by_title['apple']]
    assert _rows(client, sort='label', order='desc', page=2)[0] == [by_title['banana'], by_title['cherry']]

    # The total is of the whole list, not of the page
    assert 'in total <b>5</b>' in _rows(client, sort='label', order='desc', page=2)[1]

    # No page size: everything
    datastore.data['settings']['application']['pager_size'] = 0
    assert _rows(client, sort='label', order='desc')[0] == [by_title['date']] + [u for u in in_order if u != by_title['date']]

    delete_all_watches(client)
    rows, html = _rows(client)
    assert rows == []
    assert 'No web page change detection watches configured' in html


def test_proxies_file_is_not_read_again_for_every_watch(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    datastore = live_server.app.config['DATASTORE']
    api_key = datastore.data['settings']['application'].get('api_access_token')
    with open(os.path.join(datastore_path, 'proxies.json'), 'w') as f:
        json.dump({'proxy-one': {'label': 'Proxy one', 'url': 'http://proxy-one.test:3128'}}, f)

    reads = []
    read_proxy_list = datastore._read_proxy_list
    monkeypatch.setattr(datastore, '_read_proxy_list', lambda: reads.append(1) or read_proxy_list())

    def reads_for(make_request):
        reads.clear()
        assert make_request().status_code == 200
        return len(reads)

    def watch_list():
        return client.get(url_for('watchlist.index'))

    def matching_uuids():
        return client.get(url_for('watchlist.uuids'))

    def api_list():
        return client.get(url_for('createwatch'), headers={'x-api-key': api_key})

    url = url_for('test_endpoint', _external=True)
    for n in range(3):
        datastore.add_watch(url=f"{url}?{n}", extras={'paused': True, 'proxy': 'proxy-one'})
    with_three = [reads_for(watch_list), reads_for(matching_uuids), reads_for(api_list)]

    for n in range(3, 15):
        datastore.add_watch(url=f"{url}?{n}", extras={'paused': True, 'proxy': 'proxy-one'})
    assert [reads_for(watch_list), reads_for(matching_uuids), reads_for(api_list)] == with_three, \
        "proxies.json was read more often with more watches in the list"

    # And a proxy added between two requests is there for the next one
    with open(os.path.join(datastore_path, 'proxies.json'), 'w') as f:
        json.dump({'proxy-one': {'label': 'Proxy one', 'url': 'http://proxy-one.test:3128'},
                   'proxy-two': {'label': 'Proxy two', 'url': 'http://proxy-two.test:3128'}}, f)
    assert 'proxy-two' in datastore.proxy_list

    delete_all_watches(client)


def test_a_group_switched_on_between_two_requests_decides_the_next_one(client, live_server, measure_memory_usage, datastore_path):
    """What a list works out once is for that one list: the next request sees a setting that changed"""
    datastore = live_server.app.config['DATASTORE']
    datastore.data['settings']['application']['fetch_backend'] = 'html_requests'
    url = url_for('test_endpoint', _external=True)
    group = datastore.add_tag('fetched by a browser')
    in_group = datastore.add_watch(url=f"{url}?in-group", extras={'paused': True, 'tags': [group]})
    other = datastore.add_watch(url=f"{url}?other", extras={'paused': True})

    assert set(_rows(client, browser='html_requests')[0]) == {in_group, other}

    datastore.data['settings']['application']['tags'][group].update({'fetch_backend': 'html_webdriver', 'fetch_backend_group_mode': 'replace'})
    assert _rows(client, browser='html_requests')[0] == [other]
    assert _rows(client, browser='html_webdriver')[0] == [in_group]

    datastore.data['settings']['application']['tags'][group]['fetch_backend_group_mode'] = 'off'
    assert set(_rows(client, browser='html_requests')[0]) == {in_group, other}

    delete_all_watches(client)


def test_api_list_has_the_groups_applied_by_url_pattern(client, live_server, measure_memory_usage, datastore_path):
    datastore = live_server.app.config['DATASTORE']
    api_key = datastore.data['settings']['application'].get('api_access_token')
    url = url_for('test_endpoint', _external=True)
    by_hand = datastore.add_tag('by hand')
    second_by_hand = datastore.add_tag('second by hand')
    by_pattern = datastore.add_tag('by pattern')
    datastore.data['settings']['application']['tags'][by_pattern]['url_match_pattern'] = '*MATCH-me*'
    datastore.add_tag('no pattern, not on a watch')

    matching = datastore.add_watch(url=f"{url}?match-ME", extras={'paused': True, 'tags': [second_by_hand, by_hand]})
    plain = datastore.add_watch(url=f"{url}?plain", extras={'paused': True, 'tags': [by_hand]})
    none = datastore.add_watch(url=f"{url}?nothing", extras={'paused': True})

    listed = client.get(url_for('createwatch'), headers={'x-api-key': api_key}).json
    # Its own groups in the order the groups are kept in, then the ones by pattern
    assert listed[matching]['tags'] == [by_hand, second_by_hand, by_pattern]
    assert listed[plain]['tags'] == [by_hand]
    assert listed[none]['tags'] == []

    only = client.get(url_for('createwatch', tag='by pattern'), headers={'x-api-key': api_key}).json
    assert list(only) == [matching]

    delete_all_watches(client)

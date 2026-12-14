#!/usr/bin/env python3
"""The "Deals" view of the watch list is in order of the discount, the biggest first."""

from bs4 import BeautifulSoup
from flask import url_for

from .util import delete_all_watches


def _priced_watch(datastore, marker, last_price, price):
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True) + f'?{marker}',
                               extras={'paused': True, 'processor': 'restock_diff'})
    from changedetectionio.processors.restock_diff import Restock
    datastore.data['watching'][uuid]['restock'] = Restock({'in_stock': True, 'price': price, 'last_price': last_price, 'currency': 'USD'})
    return uuid


def _rows(client, **args):
    soup = BeautifulSoup(client.get(url_for('watchlist.index', **args)).data, 'html.parser')
    return soup, [tr['data-watch-uuid'] for tr in soup.select('tr[data-watch-uuid]')]


def test_deals_are_listed_biggest_discount_first(client, live_server, measure_memory_usage, datastore_path):
    datastore = live_server.app.config['DATASTORE']
    small = _priced_watch(datastore, 'small', 100, 95)      # -5%
    big = _priced_watch(datastore, 'big', 100, 60)          # -40%
    _priced_watch(datastore, 'dearer', 100, 120)            # +20%, not a deal
    medium = _priced_watch(datastore, 'medium', 100, 82)    # -18%

    soup, rows = _rows(client, deals=1)
    assert rows == [big, medium, small]
    assert not soup.select('.watch-table thead a.active'), "No column says it is the one sorted by"

    # A column that is clicked decides again
    _, rows = _rows(client, deals=1, sort='label', order='asc')
    assert rows == [small, medium, big], "By the address of the page, not by the discount"

    # The Deals button itself opens it by discount, whatever the list was sorted by
    soup, _ = _rows(client, sort='label', order='desc')
    deals_link = soup.select_one('#post-list-deals')['href']
    assert 'sort=' not in deals_link and 'order=' not in deals_link
    assert [tr['data-watch-uuid'] for tr in BeautifulSoup(client.get(deals_link).data, 'html.parser').select('tr[data-watch-uuid]')] == [big, medium, small]
    delete_all_watches(client)

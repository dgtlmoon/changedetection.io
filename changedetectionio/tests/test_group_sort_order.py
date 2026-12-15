#!/usr/bin/env python3
"""Groups are listed by name whatever their capitals, on the groups page and in the row of groups above the watch list."""

from bs4 import BeautifulSoup
from flask import url_for


def test_groups_are_listed_by_name_ignoring_case(client, live_server, measure_memory_usage, datastore_path):
    datastore = live_server.app.config['DATASTORE']
    for title in ('banana', 'Zebra', 'apple', 'Cherry'):
        datastore.add_tag(title=title)
    expected = ['apple', 'banana', 'Cherry', 'Zebra']

    soup = BeautifulSoup(client.get(url_for('tags.tags_overview_page')).data, 'html.parser')
    assert [a.get_text(strip=True) for a in soup.select('.group-overview-table td.title-col a')] == expected

    soup = BeautifulSoup(client.get(url_for('watchlist.index')).data, 'html.parser')
    assert [a.get_text(strip=True) for a in soup.select('#tag-lister a.button-tag:not(#tag-all):not(#tag-none)')] == expected

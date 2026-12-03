#!/usr/bin/env python3
"""The groups the watch list is filtered by are remembered (#2935).

?tag= in the address decides and is remembered, an empty ?tag= is "All" and forgets it, and without ?tag the list
comes back to the remembered groups: after the logo, saving a watch, a bulk action. Several groups can be open at
once, showing the watches in any of them or only those in every one (?tag_match=all).

The remembering tests started as the ones of #4515 by @pvarshh.
"""

from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup
from flask import url_for

from .util import delete_all_watches


def _add_group(live_server, title):
    return live_server.app.config['DATASTORE'].add_tag(title=title)


def _add_watch(live_server, marker, groups):
    datastore = live_server.app.config['DATASTORE']
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True) + f'?{marker}', extras={'paused': True})
    datastore.data['watching'][uuid]['tags'] = list(groups)
    return uuid


def _page(client, **args):
    response = client.get(url_for('watchlist.index', **args))
    assert response.status_code == 200
    return BeautifulSoup(response.data, 'html.parser')


def _open_groups(soup):
    return [a.get_text(strip=True) for a in soup.select('#tag-lister a.button-tag.active')]


def _listed(soup):
    return {tr['data-watch-uuid'] for tr in soup.select('tr[data-watch-uuid]')}


def test_group_is_remembered_without_tag_in_the_address(client, live_server, measure_memory_usage, datastore_path):
    group = _add_group(live_server, 'Remember me')
    inside = _add_watch(live_server, 'inside', [group])
    outside = _add_watch(live_server, 'outside', [])

    assert _open_groups(_page(client)) == ['All']
    assert _open_groups(_page(client, tag=group)) == ['Remember me']

    # The logo, or any other link without ?tag. Shown in place, no redirect, other filters as asked
    soup = _page(client, q='inside')
    assert _open_groups(soup) == ['Remember me']
    assert _listed(soup) == {inside}
    assert _listed(_page(client)) == {inside}

    # The links of the page say the group, also though the address did not
    unread = soup.select_one('#tag-lister a.button-tag.active')['href']
    assert 'tag=' in unread

    # "All" is an explicit, empty tag, and forgets the group
    all_link = _page(client).select_one('#tag-all')['href']
    assert parse_qs(urlparse(all_link).query, keep_blank_values=True)['tag'] == ['']
    assert _listed(BeautifulSoup(client.get(all_link).data, 'html.parser')) == {inside, outside}
    assert _open_groups(_page(client)) == ['All']
    delete_all_watches(client)


def test_another_group_replaces_the_remembered_one(client, live_server, measure_memory_usage, datastore_path):
    first = _add_group(live_server, 'First')
    second = _add_group(live_server, 'Second')
    _page(client, tag=first)
    _page(client, tag=second)
    assert _open_groups(_page(client)) == ['Second']
    # By its name works as it always did
    _page(client, tag='first')
    assert _open_groups(_page(client)) == ['First']


def test_deleted_or_unknown_group(client, live_server, measure_memory_usage, datastore_path):
    kept = _add_group(live_server, 'Kept')
    gone = _add_group(live_server, 'Gone')
    _page(client, tag=[kept, gone])
    assert sorted(_open_groups(_page(client))) == ['Gone', 'Kept']

    live_server.app.config['DATASTORE'].data['settings']['application']['tags'].pop(gone)
    assert _open_groups(_page(client)) == ['Kept'], "A deleted group drops out of what is remembered"

    # A group that is not there (an old bookmark) shows everything, and does not forget the remembered one
    assert _open_groups(_page(client, tag='no-such-group')) == ['All']
    assert _open_groups(_page(client)) == ['Kept']


def test_legacy_rss_link_ignores_remembered_group(client, live_server, measure_memory_usage, datastore_path):
    group = _add_group(live_server, 'UI only')
    _page(client, tag=group)
    response = client.get(url_for('watchlist.index', rss='true'))
    assert response.status_code == 302
    assert 'tag' not in parse_qs(urlparse(response.location).query)


def test_saving_a_watch_comes_back_to_the_remembered_group(client, live_server, measure_memory_usage, datastore_path):
    group = _add_group(live_server, 'Editing in')
    inside = _add_watch(live_server, 'inside', [group])
    _add_watch(live_server, 'outside', [])
    _page(client, tag=group)

    # The edit page opened without ?tag (from the search, a bookmark)
    response = client.post(url_for('ui.ui_edit.edit_page', uuid=inside),
                           data={'url': url_for('test_endpoint', _external=True) + '?inside', 'tags': 'Editing in',
                                 'fetch_backend': 'html_requests', 'time_between_check_use_default': 'y'})
    assert response.status_code == 302
    assert 'tag=' not in response.location, "No empty ?tag=, that would be 'All'"
    soup = BeautifulSoup(client.get(response.location).data, 'html.parser')
    assert _open_groups(soup) == ['Editing in']
    assert _listed(soup) == {inside}
    delete_all_watches(client)


def test_several_groups_any_or_all(client, live_server, measure_memory_usage, datastore_path):
    red = _add_group(live_server, 'Red')
    blue = _add_group(live_server, 'Blue')
    green = _add_group(live_server, 'Green')
    only_red = _add_watch(live_server, 'only-red', [red])
    only_blue = _add_watch(live_server, 'only-blue', [blue])
    both = _add_watch(live_server, 'both', [red, blue])
    only_green = _add_watch(live_server, 'only-green', [green])

    # One group: no choice to make, and a "+" on the other groups to add them
    soup = _page(client, tag=red)
    assert _listed(soup) == {only_red, both}
    assert not soup.select('.tag-match')
    add_blue = next(a for a in soup.select('#tag-lister a.tag-add') if 'Blue' in a['aria-label'])
    assert parse_qs(urlparse(add_blue['href']).query)['tag'] == [red, blue]

    # Two groups: in any of them, with the choice shown in line
    soup = BeautifulSoup(client.get(add_blue['href']).data, 'html.parser')
    assert sorted(_open_groups(soup)) == ['Blue', 'Red']
    assert _listed(soup) == {only_red, only_blue, both}
    radios = {r['value']: r for r in soup.select('.tag-match input[type=radio]')}
    assert radios['any'].has_attr('checked') and not radios['all'].has_attr('checked')
    assert parse_qs(urlparse(radios['all']['data-href']).query)['tag_match'] == ['all']

    # Only those in every one of them
    soup = BeautifulSoup(client.get(radios['all']['data-href']).data, 'html.parser')
    assert _listed(soup) == {both}
    assert soup.select_one('.tag-match input[value=all]').has_attr('checked')

    # Both the groups and the choice are remembered
    soup = _page(client)
    assert sorted(_open_groups(soup)) == ['Blue', 'Red']
    assert _listed(soup) == {both}
    # And "any" again is the address without tag_match
    any_href = soup.select_one('.tag-match input[value=any]')['data-href']
    assert 'tag_match' not in parse_qs(urlparse(any_href).query)
    assert _listed(BeautifulSoup(client.get(any_href).data, 'html.parser')) == {only_red, only_blue, both}

    # A group that is open with others is taken out by its own button, the last one stays
    soup = _page(client)
    red_tab = next(a for a in soup.select('#tag-lister a.button-tag.active') if a.get_text(strip=True) == 'Red')
    assert parse_qs(urlparse(red_tab['href']).query)['tag'] == [blue]
    soup = BeautifulSoup(client.get(red_tab['href']).data, 'html.parser')
    assert _open_groups(soup) == ['Blue'] and _listed(soup) == {only_blue, both}
    assert not soup.select('.tag-match')
    assert only_green not in _listed(soup)
    delete_all_watches(client)


def test_bulk_action_acts_on_the_remembered_groups(client, live_server, measure_memory_usage, datastore_path):
    red = _add_group(live_server, 'Red')
    blue = _add_group(live_server, 'Blue')
    in_red = _add_watch(live_server, 'in-red', [red])
    in_blue = _add_watch(live_server, 'in-blue', [blue])
    outside = _add_watch(live_server, 'outside', [])
    _page(client, tag=[red, blue])

    # What "select all matching" and the bulk actions go by, without ?tag in their address
    assert set(client.get(url_for('watchlist.uuids')).json['uuids']) == {in_red, in_blue}
    assert set(client.get(url_for('watchlist.uuids', tag='')).json['uuids']) == {in_red, in_blue, outside}
    delete_all_watches(client)


def test_new_watch_starts_in_the_open_groups(client, live_server, measure_memory_usage, datastore_path):
    red = _add_group(live_server, 'Red')
    blue = _add_group(live_server, 'Blue')
    soup = _page(client, tag=[red, blue])
    assert sorted(t.strip() for t in soup.select_one('#new-watch-form [name=tags]')['value'].split(',')) == ['Blue', 'Red']


def test_no_group_filter(client, live_server, measure_memory_usage, datastore_path):
    red = _add_group(live_server, 'Red')
    by_pattern = _add_group(live_server, 'By pattern')
    live_server.app.config['DATASTORE'].data['settings']['application']['tags'][by_pattern]['url_match_pattern'] = 'matched-by-url'
    in_red = _add_watch(live_server, 'in-red', [red])
    matched = _add_watch(live_server, 'matched-by-url', [])
    outside = _add_watch(live_server, 'outside', [])
    only_a_deleted_group = _add_watch(live_server, 'orphan', ['no-longer-there'])

    # "No group" is right after "All"
    soup = _page(client)
    assert [a['id'] for a in soup.select('#tag-lister > a')] == ['tag-all', 'tag-none']

    soup = BeautifulSoup(client.get(soup.select_one('#tag-none')['href']).data, 'html.parser')
    assert _open_groups(soup) == ['No group']
    assert _listed(soup) == {outside, only_a_deleted_group}
    assert not soup.select('#tag-lister a.tag-add'), "A group can't be added to \"No group\""

    # Remembered like a group, also for the bulk actions and the page to add a watch
    assert _open_groups(_page(client)) == ['No group']
    assert set(client.get(url_for('watchlist.uuids')).json['uuids']) == {outside, only_a_deleted_group}
    assert client.get(url_for('add_watch_ui.add_watch_ui_index'), follow_redirects=True).status_code == 200

    # A group replaces it, "All" forgets it
    assert _listed(_page(client, tag=red)) == {in_red}
    _page(client, tag='_none')
    assert _listed(_page(client, tag='')) == {in_red, matched, outside, only_a_deleted_group}
    assert _open_groups(_page(client)) == ['All']
    delete_all_watches(client)

#!/usr/bin/env python3
"""A watch in several groups that decide its fetch method, proxy or recheck time differently is a conflict, it is
not settled by the order of the watch's groups. Said on the watch when it is checked, and such a group is not saved
(the page and the API). See model/group_settings.py watch_check_conflict_proxy_request_timecheck()."""

import json

import pytest
from flask import url_for

from changedetectionio.model.group_settings import WatchConfigConflict, watch_check_conflict_proxy_request_timecheck
from .test_group_fetch_route import _group, _proxy_key, _watch, setup  # noqa: F401 (setup is a fixture)
from .util import set_original_response, wait_for_all_checks


def _conflict(datastore, watch_uuid):
    try:
        watch_check_conflict_proxy_request_timecheck(watch_uuid, datastore)
    except WatchConfigConflict as e:
        return e
    return None


def test_fetch_method_conflict_only_when_the_order_would_decide(client, live_server, measure_memory_usage, datastore_path, setup):
    datastore = setup
    a_uuid, a = _group(datastore, 'A', fetch_backend='html_requests', fetch_backend_group_mode='replace')
    b_uuid, b = _group(datastore, 'B', fetch_backend='html_webdriver', fetch_backend_group_mode='replace')
    watch_uuid, watch = _watch(datastore, tags=[a_uuid, b_uuid])

    conflict = _conflict(datastore, watch_uuid)
    assert conflict and conflict.setting == 'fetch method'
    assert "'A'" in conflict.message and "'B'" in conflict.message
    # Whatever the order of the watch's groups
    watch['tags'] = [b_uuid, a_uuid]
    assert _conflict(datastore, watch_uuid)

    # In one of them only, or none
    watch['tags'] = [a_uuid]
    assert not _conflict(datastore, watch_uuid)
    watch['tags'] = [a_uuid, b_uuid]

    # They say the same thing
    b['fetch_backend'] = 'html_requests'
    assert not _conflict(datastore, watch_uuid)
    b['fetch_backend'] = 'html_webdriver'

    # One is switched off, or has nothing set
    b['fetch_backend_group_mode'] = 'off'
    assert not _conflict(datastore, watch_uuid)
    b.update({'fetch_backend_group_mode': 'replace', 'fetch_backend': 'system'})
    assert not _conflict(datastore, watch_uuid)
    b['fetch_backend'] = 'html_webdriver'

    # "Instead of the watch's choice" always goes before "only if the watch is left on the default": no order in that
    b['fetch_backend_group_mode'] = 'fallback'
    assert not _conflict(datastore, watch_uuid)

    # Two fallbacks: only when they would be used, the watch has none of its own
    a['fetch_backend_group_mode'] = 'fallback'
    assert _conflict(datastore, watch_uuid)
    watch['fetch_backend'] = 'html_requests'
    assert not _conflict(datastore, watch_uuid)


def test_proxy_recheck_time_and_url_pattern_groups(client, live_server, measure_memory_usage, datastore_path, setup):
    datastore = setup
    one, two = _proxy_key(datastore, 'one'), _proxy_key(datastore, 'two')
    a_uuid, a = _group(datastore, 'A', proxy=one, proxy_group_mode='replace')
    # Applies by its URL pattern, the watch is not put in it
    b_uuid, b = _group(datastore, 'B', proxy=two, proxy_group_mode='replace', url_match_pattern='*')
    watch_uuid, watch = _watch(datastore, tags=[a_uuid])
    assert _conflict(datastore, watch_uuid).setting == 'proxy'
    b['proxy'] = one
    assert not _conflict(datastore, watch_uuid)

    a.update({'time_between_check': {'hours': 1}, 'time_between_check_group_mode': 'replace'})
    b.update({'time_between_check': {'hours': 2}, 'time_between_check_group_mode': 'replace'})
    assert _conflict(datastore, watch_uuid).setting == 'recheck time'
    b['time_between_check'] = {'hours': 1}
    assert not _conflict(datastore, watch_uuid)


def test_check_says_it_on_the_watch_and_fetches_nothing(client, live_server, measure_memory_usage, datastore_path, setup):
    datastore = setup
    set_original_response(datastore_path=datastore_path)
    # (The proxies of the fixture go nowhere, this one is fetched for real)
    datastore.data['settings']['requests']['extra_proxies'] = []
    a_uuid, _ = _group(datastore, 'A', fetch_backend='html_requests', fetch_backend_group_mode='replace')
    b_uuid, b = _group(datastore, 'B', fetch_backend='html_webdriver', fetch_backend_group_mode='replace')
    watch_uuid, watch = _watch(datastore, tags=[a_uuid, b_uuid])
    watch['paused'] = False

    client.post(url_for("ui.form_watch_checknow", uuid=watch_uuid), follow_redirects=True)
    wait_for_all_checks(client)
    assert "Groups 'A', 'B' each set the fetch method for this watch" in watch.get('last_error', '')
    assert watch.history_n == 0

    # Settled, the next check goes through
    b['fetch_backend_group_mode'] = 'off'
    client.post(url_for("ui.form_watch_checknow", uuid=watch_uuid), follow_redirects=True)
    wait_for_all_checks(client)
    assert not watch.get('last_error')
    assert watch.history_n >= 1


def test_group_is_not_saved_into_a_conflict(client, live_server, measure_memory_usage, datastore_path, setup):
    datastore = setup
    a_uuid, a = _group(datastore, 'A', fetch_backend='html_requests', fetch_backend_group_mode='replace')
    b_uuid, b = _group(datastore, 'B')
    _watch(datastore, tags=[a_uuid, b_uuid], title='In both')
    api_key = datastore.data['settings']['application'].get('api_access_token')
    headers = {'content-type': 'application/json', 'x-api-key': api_key}

    # The group's page
    res = client.post(url_for("tags.form_tag_edit_submit", uuid=b_uuid),
                      data={'title': 'B', 'fetch_backend': 'html_webdriver', 'fetch_backend_group_mode': 'replace'},
                      follow_redirects=True)
    assert b"each set the fetch method for this watch" in res.data and b"In both" in res.data
    assert b['fetch_backend_group_mode'] == 'off', "Not saved"

    # The API
    res = client.put(url_for("tag", uuid=b_uuid), headers=headers,
                     data=json.dumps({'fetch_backend': 'html_webdriver', 'fetch_backend_group_mode': 'replace'}))
    assert res.status_code == 400
    assert b"each set the fetch method for this watch" in res.data
    assert b['fetch_backend_group_mode'] == 'off'

    # A new group that would apply to the watch by its URL pattern
    res = client.post(url_for("tag"), headers=headers,
                      data=json.dumps({'title': 'C', 'url_match_pattern': '*', 'fetch_backend': 'html_webdriver',
                                       'fetch_backend_group_mode': 'replace'}))
    assert res.status_code == 400
    assert not datastore.tag_uuid_for_title('C'), "Not created"

    # The same fetch method is no conflict, and what the group is no part of is not its to refuse
    res = client.put(url_for("tag", uuid=b_uuid), headers=headers,
                     data=json.dumps({'fetch_backend': 'html_requests', 'fetch_backend_group_mode': 'replace'}))
    assert res.status_code == 200
    assert b['fetch_backend_group_mode'] == 'replace'

    # The note that said "follows the first group in its list" is gone from the group's page
    page = client.get(url_for("tags.form_tag_edit", uuid=b_uuid)).get_data(as_text=True)
    assert 'follows the first group' not in page

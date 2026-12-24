#!/usr/bin/env python3
"""The watch_validate plugin hook: a watch is not saved (its edit page, the "Add" form, the API and MCP) when core or a
plugin says why not. Core's own: groups that decide the same setting differently, see model/group_settings.py."""

import json

import pytest
from bs4 import BeautifulSoup
from flask import url_for

from changedetectionio.pluggy_interface import hookimpl, plugin_manager
from .test_group_fetch_route import _group, _proxy_key, _watch, setup  # noqa: F401 (setup is a fixture)

SCHEDULE = {'enabled': True, 'monday': {'enabled': True, 'start_time': '09:00', 'duration': {'hours': '8', 'minutes': '00'}}}


def _two_groups(datastore, setting):
    """A and B, which decide `setting` differently. Returns their uuids and what the message calls it."""
    a, b, name = {
        'fetch method': lambda: ({'fetch_backend': 'html_requests', 'fetch_backend_group_mode': 'replace'},
                                 {'fetch_backend': 'html_webdriver', 'fetch_backend_group_mode': 'replace'}, 'fetch method'),
        'proxy': lambda: ({'proxy': _proxy_key(datastore, 'one'), 'proxy_group_mode': 'replace'},
                          {'proxy': _proxy_key(datastore, 'two'), 'proxy_group_mode': 'replace'}, 'proxy'),
        'interval': lambda: ({'time_between_check': {'hours': 1}, 'time_between_check_group_mode': 'replace'},
                             {'time_between_check': {'hours': 2}, 'time_between_check_group_mode': 'replace'}, 'recheck time'),
        'schedule': lambda: ({'time_between_check': {'hours': 1}, 'time_between_check_group_mode': 'replace'},
                             {'time_between_check': {'hours': 1}, 'time_schedule_limit': SCHEDULE,
                              'time_between_check_group_mode': 'replace'}, 'recheck time'),
        'processor': lambda: ({'processor': 'restock_diff', 'processor_group_mode': 'replace'},
                              {'processor': 'text_json_diff', 'processor_group_mode': 'replace'}, 'processor'),
        'restock': lambda: ({'overrides_watch': True, 'processor_config_restock_diff': {'price_change_min': 5.0}},
                            {'overrides_watch': True, 'processor_config_restock_diff': {'price_change_min': 9.0}}, 'processor settings'),
    }[setting]()
    return _group(datastore, 'A', **a)[0], _group(datastore, 'B', **b)[0], name


def _headers(datastore):
    return {'content-type': 'application/json', 'x-api-key': datastore.data['settings']['application'].get('api_access_token')}


def _save_page(client, watch, **data):
    return client.post(url_for('ui.ui_edit.edit_page', uuid=watch['uuid']), follow_redirects=True,
                       data={'url': watch['url'], 'tags': '', 'processor': watch['processor'], 'fetch_backend': 'system',
                             'time_between_check_use_default': 'y', **data}).get_data(as_text=True)


def _put(client, datastore, uuid, data):
    return client.put(url_for('watch', uuid=uuid), headers=_headers(datastore), data=json.dumps(data))


def _titles(datastore):
    return sorted(tag['title'] for tag in datastore.data['settings']['application']['tags'].values())


@pytest.mark.parametrize('setting', ['processor', 'fetch method', 'proxy', 'interval', 'schedule', 'restock'])
def test_watch_is_not_saved_into_a_conflict(client, live_server, measure_memory_usage, datastore_path, setup, setting):
    datastore = setup
    a, b, name = _two_groups(datastore, setting)
    uuid, watch = _watch(datastore, tags=[a], title='Before', processor='restock_diff' if setting == 'restock' else 'text_json_diff')

    # The page: nothing is saved, no group is created, and what was typed is still there
    page = _save_page(client, watch, tags='A, B, Brand new', title='After')
    assert f'each set the {name} for this watch' in page and 'Updated watch' not in page
    assert 'value="After"' in page and 'A, B, Brand new' in page
    watch = datastore.data['watching'][uuid]
    assert (watch['tags'], watch['title']) == ([a], 'Before')
    assert _titles(datastore) == ['A', 'B']

    # The API
    res = _put(client, datastore, uuid, {'tags': [a, b], 'title': 'After'})
    assert res.status_code == 400 and f'each set the {name} for this watch' in res.get_data(as_text=True)
    assert (watch['tags'], watch['title']) == ([a], 'Before')

    # In B instead of A is fine
    assert _put(client, datastore, uuid, {'tags': [b]}).status_code == 200
    assert 'Updated watch' in _save_page(client, watch, tags='A')
    assert datastore.data['watching'][uuid]['tags'] == [a]


def test_url_that_a_groups_pattern_applies_to(client, live_server, measure_memory_usage, datastore_path, setup):
    datastore = setup
    a, b, _ = _two_groups(datastore, 'fetch method')
    datastore.data['settings']['application']['tags'][b]['url_match_pattern'] = '*in-group-b*'
    uuid, watch = _watch(datastore, tags=[a])
    before = watch['url']
    url = before + '?in-group-b'

    assert 'each set the fetch method' in _save_page(client, watch, url=url, tags='A')
    assert _put(client, datastore, uuid, {'url': url}).status_code == 400
    assert datastore.data['watching'][uuid]['url'] == before
    # Out of A in the same save
    assert _put(client, datastore, uuid, {'url': url, 'tags': []}).status_code == 200


def test_new_watch(client, live_server, measure_memory_usage, datastore_path, setup):
    datastore = setup
    a, b, _ = _two_groups(datastore, 'interval')
    url = url_for('test_endpoint', _external=True)

    for groups in ({'tag': 'A, B, Brand new'}, {'tags': [a, b]}, {'tag': 'A', 'tags': [b]}):
        res = client.post(url_for('createwatch'), headers=_headers(datastore), data=json.dumps({'url': url, **groups}))
        assert res.status_code == 400 and b'each set the recheck time' in res.data, groups
    assert not datastore.data['watching'] and _titles(datastore) == ['A', 'B']

    # A new watch is on the default recheck time, so two groups that are only for those are a conflict too
    for tag in datastore.data['settings']['application']['tags'].values():
        tag['time_between_check_group_mode'] = 'fallback'
    res = client.post(url_for('createwatch'), headers=_headers(datastore), data=json.dumps({'url': url, 'tags': [a, b]}))
    assert res.status_code == 400
    res = client.post(url_for('createwatch'), headers=_headers(datastore), data=json.dumps(
        {'url': url, 'tags': [a, b], 'paused': True, 'time_between_check_use_default': False, 'time_between_check': {'hours': 5}}))
    assert res.status_code == 201, res.data


def _field(form, name):
    field = form.select_one(f'[name="{name}"]')
    if field.name == 'textarea':
        return field.text
    if field.get('type') == 'radio':
        return form.select_one(f'[name="{name}"][checked]')['value']
    return field['value']


@pytest.mark.parametrize('page', ['watch list', 'add watch page'])
@pytest.mark.parametrize('problem', ['groups', 'url', 'limit'])
def test_add_form_comes_back_with_everything_in_it(client, live_server, measure_memory_usage, datastore_path, setup, monkeypatch, page, problem):
    from changedetectionio.blueprint.add_watch_ui import browser_config
    from changedetectionio.llm import evaluator
    datastore = setup
    _two_groups(datastore, 'interval')
    monkeypatch.setattr(browser_config, 'has_visual_browser', lambda *args: True)
    monkeypatch.setattr(evaluator, 'get_llm_config', lambda *args: {'model': 'x'})
    monkeypatch.setattr(type(datastore), 'watch_limit', property(lambda self: 0 if problem == 'limit' else None))

    entered = {'url': 'not a url' if problem == 'url' else url_for('test_endpoint', _external=True),
               'tags': 'A, B, Brand new' if problem == 'groups' else 'A, Brand new',
               'processor': 'restock_diff', 'llm_intent': 'When <b>it</b> is cheaper'}
    if page == 'add watch page':
        entered.update({'include_filters': '//div[@id="price"]', 'temporary_uuid': ''})
    res = client.post(url_for('ui.ui_views.form_quick_watch_add', tag=datastore.tag_uuid_for_title('B')), data=entered)

    assert res.status_code == 200, "The form, not a redirect"
    soup = BeautifulSoup(res.data, 'html.parser')
    message = {'groups': 'each set the recheck time', 'url': 'Watch protocol is not permitted or invalid URL format', 'limit': 'Watch limit reached'}[problem]
    assert message.lower() in soup.get_text().lower()
    # The styles go by this class, which is of the page and not of the address that was posted to
    assert ('blueprint-add_watch_ui' if page == 'add watch page' else 'blueprint-watchlist') in soup.body['class']
    form = soup.select_one('#new-watch-form')
    assert form.has_attr('data-shown-again')
    assert bool(form.select_one('#add-watch-selector-pane')) == (page == 'add watch page')
    for name, value in entered.items():
        assert _field(form, name) == value
    assert not datastore.data['watching']
    if problem != 'limit':
        assert _titles(datastore) == ['A', 'B']

    # Corrected
    monkeypatch.setattr(type(datastore), 'watch_limit', property(lambda self: None))
    entered.update({'url': url_for('test_endpoint', _external=True), 'tags': 'A'})
    res = client.post(url_for('ui.ui_views.form_quick_watch_add'), data=entered, follow_redirects=True)
    assert b'Watch added' in res.data
    watch, = datastore.data['watching'].values()
    assert watch['processor'] == 'restock_diff' and watch['llm_intent'] == entered['llm_intent']


def test_leaving_a_setting_to_the_groups(client, live_server, measure_memory_usage, datastore_path, setup):
    """Both groups are only for watches left on the default, giving up the watch's own choice brings the conflict"""
    datastore = setup
    a, b, _ = _two_groups(datastore, 'fetch method')
    for tag in datastore.data['settings']['application']['tags'].values():
        tag['fetch_backend_group_mode'] = 'fallback'
    uuid, watch = _watch(datastore, tags=[a, b], fetch_backend='html_requests')
    assert 'Updated watch' in _save_page(client, watch, tags='A, B', fetch_backend='html_requests')
    assert 'each set the fetch method' in _save_page(client, watch, tags='A, B', fetch_backend='system')
    assert _put(client, datastore, uuid, {'fetch_backend': 'system'}).status_code == 400
    assert datastore.data['watching'][uuid]['fetch_backend'] == 'html_requests'


def test_what_was_a_conflict_already_does_not_stop_other_changes(client, live_server, measure_memory_usage, datastore_path, setup):
    datastore = setup
    a, b, _ = _two_groups(datastore, 'fetch method')
    c, _ = _group(datastore, 'C', fetch_backend='html_requests', fetch_backend_group_mode='replace')
    uuid, _ = _watch(datastore)
    # Bulk actions are not refused, the check says it on the watch
    for title in ('A', 'B', 'C'):
        client.post(url_for('ui.form_watch_list_checkbox_operations'), follow_redirects=True,
                    data={'op': 'assign-tag', 'uuids': uuid, 'op_extradata': title})
    watch = datastore.data['watching'][uuid]
    assert set(watch['tags']) == {a, b, c}

    assert _put(client, datastore, uuid, {'paused': True, 'title': 'New'}).status_code == 200
    assert 'Updated watch' in _save_page(client, watch, tags='A, B, C', title='Newer')
    # Out of one of them, two are left
    assert _put(client, datastore, uuid, {'tags': [a, b]}).status_code == 200
    # And another conflict on top of it is refused
    d, _ = _group(datastore, 'D', time_between_check={'hours': 1}, time_between_check_group_mode='replace')
    e, _ = _group(datastore, 'E', time_between_check={'hours': 2}, time_between_check_group_mode='replace')
    res = _put(client, datastore, uuid, {'tags': [a, b, d, e]})
    assert res.status_code == 400 and b'recheck time' in res.data and b'fetch method' not in res.data


def test_group_with_other_restock_settings_is_not_saved(client, live_server, measure_memory_usage, datastore_path, setup):
    datastore = setup
    a, b, _ = _two_groups(datastore, 'restock')
    group = datastore.data['settings']['application']['tags'][b]
    uuid, watch = _watch(datastore, tags=[a, b], processor='restock_diff')

    # It was like this before it was refused: the group can be saved, and the watch is checked as it always was
    from changedetectionio.model.group_settings import watch_check_conflict_proxy_request_timecheck
    watch_check_conflict_proxy_request_timecheck(uuid, datastore)
    save = lambda data: client.put(url_for('tag', uuid=b), headers=_headers(datastore), data=json.dumps(data))
    assert save({'title': 'B2'}).status_code == 200

    assert save({'overrides_watch': False}).status_code == 200
    res = save({'overrides_watch': True})
    assert res.status_code == 400 and b'each set the processor settings' in res.data and b'Untick' in res.data
    assert not group['overrides_watch']
    # A text watch has nothing to do with restock settings
    watch['processor'] = 'text_json_diff'
    assert save({'overrides_watch': True}).status_code == 200


def test_restock_settings_count_when_a_group_makes_it_a_restock_watch(client, live_server, measure_memory_usage, datastore_path, setup):
    """A text watch, that two groups have other restock settings for, is put in the group that makes it a restock watch"""
    datastore = setup
    a, b, _ = _two_groups(datastore, 'restock')
    uuid, _ = _watch(datastore, tags=[a, b])
    for mode in ('replace', 'fallback'):
        c, _ = _group(datastore, f'C {mode}', processor='restock_diff', processor_group_mode=mode)
        res = _put(client, datastore, uuid, {'tags': [a, b, c]})
        assert res.status_code == 400 and b'each set the processor settings' in res.data
        assert _put(client, datastore, uuid, {'tags': [a, c]}).status_code == 200
        assert _put(client, datastore, uuid, {'tags': [a, b]}).status_code == 200


def test_plugin_can_refuse(client, live_server, measure_memory_usage, datastore_path, setup):
    datastore = setup
    uuid, watch = _watch(datastore, title='Before')
    seen = []

    class Plugin:
        @hookimpl
        def watch_validate(self, watch, datastore, values):
            seen.append((watch and watch['title'], values['title'], values['url']))
            if values['title'] == 'raise':
                raise RuntimeError('Broken plugin')
            return {'one': 'Not <b>this</b> title', 'two': ['First', 'Second']}.get(values['title'])

    plugin_manager.register(Plugin(), 'test_watch_validate')
    try:
        page = _save_page(client, watch, title='one')
        assert 'Not &lt;b&gt;this&lt;/b&gt; title' in page and 'Not <b>this' not in page
        assert seen[-1] == ('Before', 'one', watch['url'])
        res = _put(client, datastore, uuid, {'title': 'two'})
        assert res.status_code == 400 and res.json == 'First; Second'
        assert datastore.data['watching'][uuid]['title'] == 'Before'

        # A new watch has no stored one
        res = client.post(url_for('createwatch'), headers=_headers(datastore), data=json.dumps({'url': watch['url'], 'title': 'one'}))
        assert res.status_code == 400 and seen[-1] == (None, 'one', watch['url'])
        assert list(datastore.data['watching']) == [uuid]

        # A broken plugin doesn't stop the save
        assert _put(client, datastore, uuid, {'title': 'raise'}).status_code == 200
        assert datastore.data['watching'][uuid]['title'] == 'raise'
    finally:
        plugin_manager.unregister(name='test_watch_validate')


def test_mcp(client, live_server, measure_memory_usage, datastore_path, setup):
    from changedetectionio.blueprint.mcp import tools
    datastore = setup
    a, b, _ = _two_groups(datastore, 'proxy')
    uuid, watch = _watch(datastore, tags=[a])
    # What update_watch and create_watch of the MCP server call
    from changedetectionio.api import operations
    with pytest.raises(tools.ToolError, match='each set the proxy'):
        tools._api_call(operations.update_watch, datastore, uuid, {'tags': [a, b]})
    with pytest.raises(tools.ToolError, match='each set the proxy'):
        tools._api_call(operations.create_watch, datastore, {'url': watch['url'], 'tag': 'A, B'})

#!/usr/bin/env python3
"""A group can decide the processor of its watches, the same way as their fetch method: off by default, a fallback for
watches on the default one, or instead of the watch's own. The watch keeps its own choice, and each processor has its
own history. See model/group_settings.py and Watch.processor_in_use."""

import json
import os
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup
from flask import url_for

from changedetectionio.processors.restock_diff import Watch as RestockWatch
from .test_group_fetch_route import _group, _watch, setup  # noqa: F401 (setup is a fixture)
from .util import wait_for_all_checks, write_test_file_and_sync

RESTOCK = {'processor': 'restock_diff', 'processor_group_mode': 'replace'}
TEXT = {'processor': 'text_json_diff', 'processor_group_mode': 'replace'}
CONFLICT = "each set the processor for this watch"


def _set_page(datastore_path, price, text='Some text'):
    write_test_file_and_sync(os.path.join(datastore_path, "endpoint-content.txt"), f"""<html><body><p>{text}</p>
      <script type="application/ld+json">{{"@context": "https://schema.org/", "@type": "Product", "name": "Thing",
      "offers": {{"@type": "Offer", "priceCurrency": "EUR", "price": "{price}", "availability": "https://schema.org/InStock"}}}}</script>
      </body></html>""")


@pytest.fixture
def pages(setup, datastore_path):  # noqa: F811
    # (The proxies of the fixture go nowhere, these are fetched for real)
    setup.data['settings']['requests']['extra_proxies'] = []
    _set_page(datastore_path, '10.00')
    return setup


def _check(client, datastore, uuid):
    client.post(url_for("ui.form_watch_checknow", uuid=uuid), follow_redirects=True)
    wait_for_all_checks(client)
    # Another object when its processor changed
    return datastore.data['watching'][uuid]


def _newest(watch):
    return watch.get_history_snapshot(timestamp=watch.newest_history_key)


def _badge(client, uuid, **filters):
    """The short name of the processor in the watch's row of the watch list, None when it has no row"""
    soup = BeautifulSoup(client.get(url_for('watchlist.index', **filters)).data, 'html.parser')
    row = soup.select_one(f'tr[data-watch-uuid="{uuid}"]')
    return row and row.select_one('.processor-badge').get_text(strip=True)


def _save_by_page(client, uuid, data):
    return client.post(url_for("tags.form_tag_edit_submit", uuid=uuid), data=data, follow_redirects=True)


def _api_headers(datastore):
    return {'content-type': 'application/json', 'x-api-key': datastore.data['settings']['application'].get('api_access_token')}


def _save_by_api(client, datastore, uuid, data):
    return client.put(url_for("tag", uuid=uuid), headers=_api_headers(datastore), data=json.dumps(data))


def test_modes(client, live_server, measure_memory_usage, datastore_path, setup):  # noqa: F811
    datastore = setup
    group_uuid, group = _group(datastore, 'Shops')
    assert group['processor_group_mode'] == 'off'
    group['processor'] = 'restock_diff'
    _, watch = _watch(datastore, tags=[group_uuid])
    assert watch.processor_in_use == 'text_json_diff', "Set up but not switched on"
    # A group from before the setting existed
    del group['processor_group_mode']
    assert watch.processor_in_use == 'text_json_diff'

    group['processor_group_mode'] = 'fallback'
    assert watch.processor_in_use == 'restock_diff'
    assert watch['processor'] == 'text_json_diff', "The watch's own choice stays what it is"

    # A watch with one of its own: only 'replace' goes before that
    group['processor'] = 'text_json_diff'
    watch['processor'] = 'restock_diff'
    assert watch.processor_in_use == 'restock_diff'
    group['processor_group_mode'] = 'replace'
    assert watch.processor_in_use == 'text_json_diff'

    del datastore.data['settings']['application']['tags'][group_uuid]
    assert watch.processor_in_use == 'restock_diff', "The group was deleted"


@pytest.mark.parametrize('save_by', ['page', 'api'])
def test_group_by_url_pattern_makes_its_watches_restock(client, live_server, measure_memory_usage, datastore_path, pages, save_by):
    datastore = pages
    uuid, watch = _watch(datastore)
    watch = _check(client, datastore, uuid)
    assert watch.history_n == 1 and 'Some text' in _newest(watch)

    group_uuid, group = _group(datastore, 'Shops')
    settings = {'title': 'Shops', 'url_match_pattern': '*/test-endpoint*', **RESTOCK}
    if save_by == 'page':
        assert b'Updated' in _save_by_page(client, group_uuid, settings).data
    else:
        assert _save_by_api(client, datastore, group_uuid, settings).status_code == 200
    assert (group['processor'], group['processor_group_mode']) == ('restock_diff', 'replace')

    # At once, not from the next check: its notification body can have {{ restock.price }} in it
    watch = datastore.data['watching'][uuid]
    assert isinstance(watch, RestockWatch) and 'restock' in watch.extra_notification_token_values()
    assert watch.history_n == 0, "The history of the other processor is not shown as this one's"

    # The page is the same as when it was checked for its text, it is not skipped for that
    watch = _check(client, datastore, uuid)
    assert not watch.get('last_error')
    assert watch['restock']['price'] == 10.0
    assert watch.history_n == 1 and 'Price: 10' in _newest(watch)
    assert watch['processor'] == 'text_json_diff'

    page = client.get(url_for('watchlist.index')).get_data(as_text=True)
    assert 'processor-badge-restock_diff' in page
    assert uuid in client.get(url_for('watchlist.index', processor='restock_diff')).get_data(as_text=True)

    # Its edit page says who decided it, and saving that page does not make it the watch's own
    page = client.get(url_for('ui.ui_edit.edit_page', uuid=uuid)).get_data(as_text=True)
    assert f'Decided by group <a href="{url_for("tags.form_tag_edit", uuid=group_uuid)}#general"' in page
    client.post(url_for('ui.ui_edit.edit_page', uuid=uuid), follow_redirects=True,
                data={'url': watch['url'], 'processor': 'text_json_diff', 'fetch_backend': 'html_requests', 'time_between_check_use_default': 'y'})
    wait_for_all_checks(client)
    watch = datastore.data['watching'][uuid]
    assert watch['processor'] == 'text_json_diff' and watch.processor_in_use == 'restock_diff'
    assert isinstance(watch, RestockWatch)

    # The API gives the watch's own, sending back what it gave changes nothing. What was found is of the one in use
    res = client.get(url_for('watch', uuid=uuid), headers=_api_headers(datastore))
    assert res.json['processor'] == 'text_json_diff' and res.json['processor_state_restock_diff']['price'] == 10.0
    assert 'last_checked_processor' not in res.json and 'previous_md5_by_processor' not in res.json

    # A watch that is added later is one too
    other_uuid, _ = _watch(datastore)
    assert _check(client, datastore, other_uuid)['restock']['price'] == 10.0


def test_going_back_and_forth_is_not_a_change(client, live_server, measure_memory_usage, datastore_path, pages):
    datastore = pages
    group_uuid, group = _group(datastore, 'Shops', processor='restock_diff')
    uuid, _ = _watch(datastore, tags=[group_uuid])
    assert _check(client, datastore, uuid).history_n == 1
    _set_page(datastore_path, '10.00', text='Other text')
    assert _check(client, datastore, uuid).history_n == 2

    for _ in range(2):
        assert _save_by_api(client, datastore, group_uuid, {'processor_group_mode': 'replace'}).status_code == 200
        watch = _check(client, datastore, uuid)
        assert (watch.processor_in_use, watch.history_n) == ('restock_diff', 1)

        assert _save_by_api(client, datastore, group_uuid, {'processor_group_mode': 'off'}).status_code == 200
        watch = datastore.data['watching'][uuid]
        assert watch.history_n == 2 and not isinstance(watch, RestockWatch), "Its history is back"
        watch = _check(client, datastore, uuid)
        assert watch.history_n == 2, "Same page as the last time it was checked for its text"

    # What did change in the meantime is found
    _save_by_api(client, datastore, group_uuid, {'processor_group_mode': 'replace'})
    _set_page(datastore_path, '9.00', text='Third text')
    assert _check(client, datastore, uuid)['restock']['price'] == 9.0
    _save_by_api(client, datastore, group_uuid, {'processor_group_mode': 'off'})
    watch = _check(client, datastore, uuid)
    assert watch.history_n == 3 and 'Third text' in _newest(watch)


def test_the_watch_itself_stays_the_same_and_the_list_shows_the_processor_in_use(client, live_server, measure_memory_usage, datastore_path, pages):
    datastore = pages
    group_uuid, group = _group(datastore, 'Shops', processor='restock_diff')
    uuid, watch = _watch(datastore, tags=[group_uuid], title='The watch')
    watch = _check(client, datastore, uuid)
    data_dir, date_created = watch.data_dir, watch['date_created']
    directories = sorted(e.name for e in os.scandir(datastore.datastore_path) if e.is_dir())
    assert _badge(client, uuid) == 'Text'

    for mode, badge, other in (('replace', 'Restock', 'text_json_diff'), ('off', 'Text', 'restock_diff'), ('fallback', 'Restock', 'text_json_diff')):
        assert _save_by_api(client, datastore, group_uuid, {'processor_group_mode': mode}).status_code == 200
        # In the list at once, and still after a check
        for checked in (False, True):
            if checked:
                _check(client, datastore, uuid)
            assert _badge(client, uuid) == badge
            assert _badge(client, uuid, processor=other) is None, "Not in the list of the other processor"

            # The same watch in the same place, with its own choice, in memory and on disk
            assert list(datastore.data['watching']) == [uuid]
            watch = datastore.data['watching'][uuid]
            assert (watch['uuid'], watch.data_dir, watch['date_created']) == (uuid, data_dir, date_created)
            assert (watch['processor'], watch['title'], watch['tags']) == ('text_json_diff', 'The watch', [group_uuid])
            watch.commit()
            with open(os.path.join(data_dir, 'watch.json')) as f:
                stored = json.load(f)
            assert (stored['uuid'], stored['processor']) == (uuid, 'text_json_diff')
            assert sorted(e.name for e in os.scandir(datastore.datastore_path) if e.is_dir()) == directories
        assert group['uuid'] == group_uuid


@pytest.mark.parametrize('save_by', ['page', 'api'])
def test_group_is_not_saved_when_another_one_sets_another_processor(client, live_server, measure_memory_usage, datastore_path, pages, save_by):
    datastore = pages
    a_uuid, _ = _group(datastore, 'A', **RESTOCK)
    b_uuid, b = _group(datastore, 'B')
    _watch(datastore, tags=[a_uuid], title='The watch')

    def save(**data):
        if save_by == 'page':
            res = _save_by_page(client, b_uuid, {'title': 'B', **data})
            return CONFLICT.encode() not in res.data, res
        res = _save_by_api(client, datastore, b_uuid, data)
        assert res.status_code in (200, 400)
        return res.status_code == 200, res

    # B gets the watch by its URL pattern, in the same request
    saved, res = save(url_match_pattern='*/test-endpoint*', **TEXT)
    assert not saved and CONFLICT.encode() in res.data and b'The watch' in res.data
    assert b['processor_group_mode'] == 'off' and not b['url_match_pattern'], "Nothing of it is saved"

    # No conflict: for other watches, only a fallback, switched off, or the same processor
    assert save(url_match_pattern='*/something-else*', **TEXT)[0]
    # .. until the pattern alone would make it one
    assert not save(url_match_pattern='*/test-endpoint*')[0]
    assert save(url_match_pattern='*/test-endpoint*', processor='text_json_diff', processor_group_mode='fallback')[0]
    assert not save(processor_group_mode='replace')[0]
    assert save(processor='text_json_diff', processor_group_mode='off')[0]
    assert save(**RESTOCK)[0]
    assert not save(processor='text_json_diff')[0], "Only the processor was changed"
    assert (b['processor'], b['processor_group_mode']) == ('restock_diff', 'replace')


def test_api_new_group_and_values(client, live_server, measure_memory_usage, datastore_path, pages):
    datastore = pages
    a_uuid, _ = _group(datastore, 'A', **RESTOCK)
    uuid, _ = _watch(datastore, tags=[a_uuid])

    def create(**data):
        return client.post(url_for("tag"), headers=_api_headers(datastore), data=json.dumps(data))

    res = create(title='C', url_match_pattern='*', **TEXT)
    assert res.status_code == 400 and CONFLICT.encode() in res.data
    assert not datastore.tag_uuid_for_title('C'), "Not created"

    assert create(title='D', processor='not_a_processor', processor_group_mode='replace').status_code == 400
    assert create(title='D', processor='restock_diff', processor_group_mode='sometimes').status_code == 400
    assert not datastore.tag_uuid_for_title('D')

    # A new group applies at once, and what the API gives for it can be sent back
    del datastore.data['settings']['application']['tags'][a_uuid]
    res = create(title='E', url_match_pattern='*', **RESTOCK)
    assert res.status_code == 201
    assert isinstance(datastore.data['watching'][uuid], RestockWatch)
    group = client.get(url_for("tag", uuid=res.json['uuid']), headers=_api_headers(datastore)).json
    assert (group['processor'], group['processor_group_mode']) == ('restock_diff', 'replace')
    assert _save_by_api(client, datastore, group['uuid'], group).status_code == 200


def test_conflict_that_came_later_is_said_on_the_watch(client, live_server, measure_memory_usage, datastore_path, pages):
    """Each group was fine when it was saved, then the watch was put in both"""
    datastore = pages
    a_uuid, _ = _group(datastore, 'A', **RESTOCK)
    b_uuid, b = _group(datastore, 'B', **TEXT)
    uuid, _ = _watch(datastore, tags=[a_uuid, b_uuid])

    watch = _check(client, datastore, uuid)
    assert f"Groups 'A', 'B' {CONFLICT}" in watch.get('last_error')
    assert not [f for f in os.listdir(watch.data_dir) if f.startswith('history')], "In no history"
    assert not watch.get('last_checked_processor')

    b['processor_group_mode'] = 'off'
    watch = _check(client, datastore, uuid)
    assert not watch.get('last_error') and watch['restock']['price'] == 10.0


def test_processor_that_is_not_installed(client, live_server, measure_memory_usage, datastore_path, pages):
    datastore = pages
    group_uuid, _ = _group(datastore, 'Shops', processor='removed_plugin', processor_group_mode='replace')
    uuid, _ = _watch(datastore, tags=[group_uuid])
    watch = _check(client, datastore, uuid)
    assert 'removed_plugin' in watch.get('last_error'), "Said on the watch, not checked with something else"
    for page in (url_for('watchlist.index'), url_for('ui.ui_edit.edit_page', uuid=uuid), url_for('tags.form_tag_edit', uuid=group_uuid)):
        assert client.get(page).status_code == 200


def test_group_changed_while_the_watch_is_checked(client, live_server, measure_memory_usage, datastore_path, pages):
    from changedetectionio.processors.text_json_diff.processor import perform_site_check
    datastore = pages
    group_uuid, group = _group(datastore, 'Shops', processor='restock_diff')
    uuid, _ = _watch(datastore, tags=[group_uuid])
    original = perform_site_check.run_changedetection

    def switched_on_meanwhile(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        group['processor_group_mode'] = 'replace'
        datastore.group_was_changed(group_uuid)
        return result

    with patch.object(perform_site_check, 'run_changedetection', switched_on_meanwhile):
        watch = _check(client, datastore, uuid)
    assert watch.processor_in_use == 'restock_diff' and watch.history_n == 0, "The text is not in the price history"
    watch = _check(client, datastore, uuid)
    assert watch.history_n == 1 and 'Price: 10' in _newest(watch)


def test_group_switched_on_and_off_while_the_watch_is_checked(client, live_server, measure_memory_usage, datastore_path, pages):
    """Same processor as at the start, but the watch became another object twice"""
    from changedetectionio.processors.text_json_diff.processor import perform_site_check
    datastore = pages
    group_uuid, group = _group(datastore, 'Shops', processor='restock_diff')
    uuid, _ = _watch(datastore, tags=[group_uuid])
    original = perform_site_check.run_changedetection

    def switched_twice(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        for mode in ('replace', 'off'):
            group['processor_group_mode'] = mode
            datastore.group_was_changed(group_uuid)
        return result

    with patch.object(perform_site_check, 'run_changedetection', switched_twice):
        watch = _check(client, datastore, uuid)
    assert watch.history_n == 1 and 'Some text' in _newest(watch)
    assert _check(client, datastore, uuid).history_n == 1


def test_price_drop_is_no_deal_once_it_is_a_text_watch(client, live_server, measure_memory_usage, datastore_path, pages):
    datastore = pages
    group_uuid, group = _group(datastore, 'Shops', **RESTOCK)
    uuid, _ = _watch(datastore, tags=[group_uuid])
    _check(client, datastore, uuid)
    _set_page(datastore_path, '8.00')
    _check(client, datastore, uuid)
    assert _badge(client, uuid, deals='1') == 'Restock'

    group['processor_group_mode'] = 'off'
    assert _badge(client, uuid, deals='1') is None
    assert _badge(client, uuid) == 'Text'


def test_api_settings_for_the_watchs_own_processor_while_a_group_decides_it(client, live_server, measure_memory_usage, datastore_path, pages):
    datastore = pages
    group_uuid, group = _group(datastore, 'Texts', **TEXT)
    uuid, _ = _watch(datastore, tags=[group_uuid], processor='restock_diff')
    headers = _api_headers(datastore)
    res = client.put(url_for('watch', uuid=uuid), headers=headers,
                     data=json.dumps({'processor_config_restock_diff': {'price_change_min': 5.0}}))
    assert res.status_code == 200, res.data
    group['processor_group_mode'] = 'off'
    res = client.get(url_for('watch', uuid=uuid), headers=headers)
    assert res.json['processor_config_restock_diff']['price_change_min'] == 5.0


def test_restock_token_in_a_watch_before_its_first_check(client, live_server, measure_memory_usage, datastore_path, pages):
    datastore = pages
    uuid, watch = _watch(datastore)
    group_uuid, _ = _group(datastore, 'Shops', **RESTOCK)
    # Put in the group by something else than its edit page
    watch['tags'] = [group_uuid]
    res = client.post(url_for('ui.ui_edit.edit_page', uuid=uuid), follow_redirects=True,
                      data={'url': watch['url'], 'tags': 'Shops', 'processor': 'text_json_diff', 'fetch_backend': 'html_requests',
                            'time_between_check_use_default': 'y', 'notification_body': 'Now {{ restock.price }}'})
    assert b'Updated watch' in res.data
    wait_for_all_checks(client)


def test_after_a_restart(client, live_server, measure_memory_usage, datastore_path, pages):
    from changedetectionio.store import ChangeDetectionStore
    datastore = pages
    group_uuid, group = _group(datastore, 'Shops', **RESTOCK)
    text_uuid, text_group = _group(datastore, 'Texts', processor='text_json_diff')
    group.commit()
    text_group.commit()
    uuid, _ = _watch(datastore, tags=[group_uuid])
    watch = _check(client, datastore, uuid)
    watch.commit()
    datastore.commit()

    reloaded = ChangeDetectionStore(datastore_path=datastore.datastore_path, include_default_watches=False)
    try:
        tags = reloaded.data['settings']['application']['tags']
        assert tags[text_uuid]['processor'] == 'text_json_diff', "What was chosen, it used to be made restock_diff"
        watch = reloaded.data['watching'][uuid]
        assert isinstance(watch, RestockWatch) and watch.history_n == 1 and 'Price: 10' in _newest(watch)
    finally:
        reloaded.stop_thread = True

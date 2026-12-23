#!/usr/bin/env python3
"""A group that is not there (deleted in another tab, or a made-up address) is answered with "Tag not found" on its
pages and 404 by the API, never with a 500 (#5063)."""
import json

import pytest
from flask import url_for

NO_SUCH_GROUP = '11111111-2222-3333-4444-555555555555'


def test_saving_the_edit_page_of_a_group_that_was_deleted(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_tag('Shops')

    # The edit page is open in one tab..
    assert client.get(url_for('tags.form_tag_edit', uuid=uuid)).status_code == 200
    # ..the group is deleted in another..
    client.post(url_for('tags.delete', uuid=uuid), follow_redirects=True)
    assert uuid not in datastore.data['settings']['application']['tags']
    # ..and Save is clicked in the first
    res = client.post(url_for('tags.form_tag_edit_submit', uuid=uuid), data={'title': 'Shops', 'tag_colour': '#ff0000'})
    assert res.status_code == 302 and res.headers['Location'].endswith(url_for('watchlist.index'))
    res = client.post(url_for('tags.form_tag_edit_submit', uuid=uuid), data={'title': 'Shops'}, follow_redirects=True)
    assert res.status_code == 200
    assert b'Tag not found' in res.data and b'Updated' not in res.data
    assert uuid not in datastore.data['settings']['application']['tags'], 'saving must not bring it back'


@pytest.mark.parametrize('uuid', [NO_SUCH_GROUP, 'first'])
def test_pages_of_a_group_that_is_not_there(client, live_server, measure_memory_usage, datastore_path, uuid):
    """'first' with no groups at all is the same case"""
    datastore = client.application.config.get('DATASTORE')
    assert not datastore.data['settings']['application']['tags']

    res = client.get(url_for('tags.form_tag_edit', uuid=uuid), follow_redirects=True)
    assert res.status_code == 200 and b'Tag not found' in res.data
    res = client.post(url_for('tags.form_tag_edit_submit', uuid=uuid), data={'title': 'x'}, follow_redirects=True)
    assert res.status_code == 200 and b'Tag not found' in res.data

    for action, said_before in (('tags.mute', b'is muted'), ('tags.delete', b'Tag deleted'), ('tags.unlink', b'Unlinking tag')):
        res = client.post(url_for(action, uuid=uuid), follow_redirects=True)
        assert res.status_code == 200, action
        assert b'Tag not found' in res.data, action
        assert said_before not in res.data, f'{action} must not say it did something'
    assert not datastore.data['settings']['application']['tags']


def test_the_actions_still_work_on_a_group_that_is_there(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_tag('Shops')
    tags = datastore.data['settings']['application']['tags']

    res = client.post(url_for('tags.mute', uuid=uuid), follow_redirects=True)
    assert b'is muted' in res.data and tags[uuid]['notification_muted'] is True
    res = client.post(url_for('tags.mute', uuid='first'), follow_redirects=True)
    assert b'is unmuted' in res.data and tags[uuid]['notification_muted'] is False

    res = client.post(url_for('tags.form_tag_edit_submit', uuid='first'), data={'title': 'Stores'}, follow_redirects=True)
    assert b'Updated' in res.data and tags[uuid]['title'] == 'Stores'
    assert b'Unlinking tag' in client.post(url_for('tags.unlink', uuid=uuid), follow_redirects=True).data
    assert b'Tag deleted' in client.post(url_for('tags.delete', uuid=uuid), follow_redirects=True).data
    assert uuid not in tags


def test_api_answers_404_for_a_group_that_is_not_there(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    headers = {'content-type': 'application/json', 'x-api-key': datastore.data['settings']['application'].get('api_access_token')}
    address = url_for('tag', uuid=NO_SUCH_GROUP)

    assert client.get(address, headers=headers).status_code == 404
    assert client.put(address, data=json.dumps({'title': 'x'}), headers=headers).status_code == 404
    assert client.delete(address, headers=headers).status_code == 404
    for query in ('muted=muted', 'muted=unmuted', 'recheck=true'):
        assert client.get(f'{address}?{query}', headers=headers).status_code == 404, query

    # ..and deleted through the API, then asked for again
    uuid = datastore.add_tag('Shops')
    assert client.delete(url_for('tag', uuid=uuid), headers=headers).status_code in (200, 204)
    assert client.put(url_for('tag', uuid=uuid), data=json.dumps({'title': 'x'}), headers=headers).status_code == 404

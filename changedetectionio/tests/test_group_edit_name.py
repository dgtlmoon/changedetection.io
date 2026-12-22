#!/usr/bin/env python3
"""Saving a group's edit page: a group that no longer exists is not a 500, and a group can't be renamed to no name
or to the name of another group (adding a group refuses both, and every lookup by name would find only one of them)."""
import json
import uuid as uuid_builder

from flask import url_for


def _titles(datastore):
    return sorted(t.get('title') for t in datastore.data['settings']['application']['tags'].values())


def test_group_edit_save_of_deleted_group(client, live_server, measure_memory_usage, datastore_path):
    # E.g. deleted in another tab while its edit page was still open
    res = client.post(url_for('tags.form_tag_edit_submit', uuid=str(uuid_builder.uuid4())),
                      data={'title': 'Shops'}, follow_redirects=True)
    assert res.status_code == 200
    assert b'Tag not found' in res.data


def test_group_rename_to_existing_or_blank_name_ui(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config['DATASTORE']
    datastore.data['settings']['application']['tags'].clear()
    datastore.add_tag('Shops')
    news = datastore.add_tag('News')

    res = client.post(url_for('tags.form_tag_edit_submit', uuid=news), data={'title': 'shops'}, follow_redirects=True)
    assert b'already exists' in res.data
    res = client.post(url_for('tags.form_tag_edit_submit', uuid=news), data={'title': '   '}, follow_redirects=True)
    assert b'Field is required' in res.data
    assert _titles(datastore) == ['News', 'Shops']

    # Its own name in other capitals is fine
    client.post(url_for('tags.form_tag_edit_submit', uuid=news), data={'title': 'NEWS'}, follow_redirects=True)
    assert _titles(datastore) == ['NEWS', 'Shops']
    datastore.data['settings']['application']['tags'].clear()


def test_group_rename_to_existing_or_blank_name_api(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config['DATASTORE']
    datastore.data['settings']['application']['tags'].clear()
    api_key = datastore.data['settings']['application'].get('api_access_token')
    headers = {'x-api-key': api_key, 'content-type': 'application/json'}
    client.post(url_for('tag'), data=json.dumps({'title': 'Shops'}), headers=headers)
    news = client.post(url_for('tag'), data=json.dumps({'title': 'News'}), headers=headers).json['uuid']

    res = client.put(url_for('tag', uuid=news), data=json.dumps({'title': 'shops'}), headers=headers)
    assert res.status_code == 400, res.data
    res = client.put(url_for('tag', uuid=news), data=json.dumps({'title': '   '}), headers=headers)
    assert res.status_code == 400, res.data
    assert _titles(datastore) == ['News', 'Shops']

    res = client.put(url_for('tag', uuid=news), data=json.dumps({'title': 'NEWS'}), headers=headers)
    assert res.status_code == 200, res.data
    assert _titles(datastore) == ['NEWS', 'Shops']
    datastore.data['settings']['application']['tags'].clear()


def test_groups_that_already_share_a_name_can_still_be_saved(client, live_server, measure_memory_usage, datastore_path):
    # From before this check: two groups called "Shops". Saving either one without renaming it is not refused.
    datastore = client.application.config['DATASTORE']
    tags = datastore.data['settings']['application']['tags']
    tags.clear()
    datastore.add_tag('Shops')
    second = datastore.add_tag('Other')
    tags[second]['title'] = 'Shops'

    res = client.post(url_for('tags.form_tag_edit_submit', uuid=second), data={'title': 'Shops'}, follow_redirects=True)
    assert b'already exists' not in res.data

    api_key = datastore.data['settings']['application'].get('api_access_token')
    headers = {'x-api-key': api_key, 'content-type': 'application/json'}
    res = client.put(url_for('tag', uuid=second), data=json.dumps({'title': 'Shops'}), headers=headers)
    assert res.status_code == 200, res.data
    tags.clear()

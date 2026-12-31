#!/usr/bin/env python3
"""Renaming a group follows the rules of adding one: it needs a name, and not the name of another group (#5064).

What finds a group by its name takes the first one with that name, so a second "Shops" could not be reached by it.
Checked in one place (datastore.group_title_problem()) for the edit page, the API and MCP.
"""
import json

import pytest
from flask import url_for

from .util import new_mcp_token


def _tags(datastore):
    return datastore.data['settings']['application']['tags']


def _two_groups(client):
    datastore = client.application.config.get('DATASTORE')
    return datastore, datastore.add_tag('Shops'), datastore.add_tag('News')


@pytest.mark.parametrize('new_name', ['shops', '  SHOPS  ', 'Shops'])
def test_edit_page_refuses_the_name_of_another_group(client, live_server, measure_memory_usage, datastore_path, new_name):
    datastore, shops, news = _two_groups(client)

    res = client.post(url_for('tags.form_tag_edit_submit', uuid=news), data={'title': new_name}, follow_redirects=True)
    assert f'The tag &#34;{new_name.strip()}&#34; already exists'.encode() in res.data
    assert b'Updated' not in res.data
    assert _tags(datastore)[news]['title'] == 'News'
    assert datastore.tag_uuid_for_title('news') == news, 'News can still be found by its name'


@pytest.mark.parametrize('new_name', ['', '   ', '\t'])
def test_edit_page_refuses_no_name(client, live_server, measure_memory_usage, datastore_path, new_name):
    datastore, shops, news = _two_groups(client)

    res = client.post(url_for('tags.form_tag_edit_submit', uuid=news), data={'title': new_name}, follow_redirects=True)
    assert b'Field is required.' in res.data
    assert b'Updated' not in res.data
    assert _tags(datastore)[news]['title'] == 'News'


def test_edit_page_still_renames(client, live_server, measure_memory_usage, datastore_path):
    datastore, shops, news = _two_groups(client)

    # Its own name in other capitals
    res = client.post(url_for('tags.form_tag_edit_submit', uuid=news), data={'title': 'NEWS'}, follow_redirects=True)
    assert b'Updated' in res.data
    assert _tags(datastore)[news]['title'] == 'NEWS'

    # A new name, kept without the spaces around it so it is found by that name
    res = client.post(url_for('tags.form_tag_edit_submit', uuid=news), data={'title': '  Headlines '}, follow_redirects=True)
    assert b'Updated' in res.data
    assert _tags(datastore)[news]['title'] == 'Headlines'
    assert datastore.tag_uuid_for_title('headlines') == news

    # The name that News gave up is free again
    res = client.post(url_for('tags.form_tag_edit_submit', uuid=shops), data={'title': 'News'}, follow_redirects=True)
    assert b'Updated' in res.data
    assert _tags(datastore)[shops]['title'] == 'News'


def test_a_group_that_already_has_such_a_name_can_still_be_saved(client, live_server, measure_memory_usage, datastore_path):
    """From before this was checked: two groups with one name, and one with no name. Their other settings must still
    save (the edit page always sends the name along), only giving them such a name again is refused."""
    datastore, shops, news = _two_groups(client)
    _tags(datastore)[news]['title'] = 'Shops'
    nameless = datastore.add_tag('Temp')
    _tags(datastore)[nameless]['title'] = ''

    res = client.post(url_for('tags.form_tag_edit_submit', uuid=news), data={'title': 'Shops', 'tag_colour': '#ff0000'}, follow_redirects=True)
    assert b'Updated' in res.data and _tags(datastore)[news]['tag_colour'] == '#ff0000'
    res = client.post(url_for('tags.form_tag_edit_submit', uuid=nameless), data={'title': '', 'tag_colour': '#00ff00'}, follow_redirects=True)
    assert b'Updated' in res.data and _tags(datastore)[nameless]['tag_colour'] == '#00ff00'

    # ..and each can be given a name of its own
    res = client.post(url_for('tags.form_tag_edit_submit', uuid=nameless), data={'title': 'Blogs'}, follow_redirects=True)
    assert b'Updated' in res.data and _tags(datastore)[nameless]['title'] == 'Blogs'
    # ..but not go back to the shared one
    res = client.post(url_for('tags.form_tag_edit_submit', uuid=nameless), data={'title': 'shops'}, follow_redirects=True)
    assert b'already exists' in res.data and _tags(datastore)[nameless]['title'] == 'Blogs'


def test_api_put(client, live_server, measure_memory_usage, datastore_path):
    datastore, shops, news = _two_groups(client)
    headers = {'content-type': 'application/json', 'x-api-key': datastore.data['settings']['application'].get('api_access_token')}

    def put(uuid, **data):
        return client.put(url_for('tag', uuid=uuid), data=json.dumps(data), headers=headers)

    for taken in ('shops', '  SHOPS  ', 'Shops'):
        res = put(news, title=taken)
        assert res.status_code == 400, taken
        assert res.json == f'title: the group "{taken.strip()}" already exists'
    # No name is refused by the API specification already (Tag.title), before any of our own code
    for blank in ('', '   ', '\t', None):
        res = put(news, title=blank)
        assert res.status_code == 400, repr(blank)
        assert res.json['message'].startswith('Validation failed: title:'), repr(blank)
    assert _tags(datastore)[news]['title'] == 'News'
    # ..and the same for a new group
    for blank in ('', '   ', None):
        res = client.post(url_for('tag'), data=json.dumps({'title': blank}), headers=headers)
        assert res.status_code == 400 and res.json['message'].startswith('Validation failed: title:'), repr(blank)
    assert len(_tags(datastore)) == 2

    # Nothing of a refused request is saved, also not what came with the name
    res = put(news, title='shops', tag_colour='#ff0000')
    assert res.status_code == 400 and not _tags(datastore)[news].get('tag_colour')

    # Without a name in it the name is left alone
    assert put(news, tag_colour='#ff0000').status_code == 200
    assert _tags(datastore)[news]['title'] == 'News' and _tags(datastore)[news]['tag_colour'] == '#ff0000'

    assert put(news, title='NEWS').status_code == 200
    assert put(news, title='  Headlines ').status_code == 200
    assert _tags(datastore)[news]['title'] == 'Headlines'
    assert put(shops, title='News').status_code == 200


def test_no_name_is_refused_without_the_api_specification_too(client, live_server, measure_memory_usage, datastore_path):
    """update_tag() is also what MCP calls, which does not go through the API specification"""
    from changedetectionio.api.operations import ApiError, update_tag
    datastore, shops, news = _two_groups(client)
    for blank in ('', '   ', None):
        with pytest.raises(ApiError, match='a group needs a name'):
            update_tag(datastore, news, {'title': blank})
    assert _tags(datastore)[news]['title'] == 'News'


def test_mcp_update_tag(client, live_server, measure_memory_usage, datastore_path):
    datastore, shops, news = _two_groups(client)
    datastore.data['settings']['application']['mcp_enabled'] = True
    token = new_mcp_token(client)

    def update_tag(**arguments):
        res = client.post('/mcp/v1', data=json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                                     'params': {'name': 'update_tag', 'arguments': arguments}}),
                          content_type='application/json', headers={'Authorization': f'Bearer {token}'})
        assert res.status_code == 200, res.data
        return res.json['result']

    result = update_tag(tag=news, title='shops')
    assert result['isError'] is True and 'already exists' in result['content'][0]['text']
    result = update_tag(tag=news, title='  ')
    assert result['isError'] is True and 'a group needs a name' in result['content'][0]['text']
    assert _tags(datastore)[news]['title'] == 'News'

    assert update_tag(tag=news, title='Headlines')['isError'] is False
    assert _tags(datastore)[news]['title'] == 'Headlines'

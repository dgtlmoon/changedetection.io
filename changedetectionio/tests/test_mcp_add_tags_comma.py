#!/usr/bin/env python3
"""MCP add_tags makes a group for a name that isn't one yet, it refuses a new name with a comma in it the same as
create_tag and the Groups page do (a comma is what goes between several groups)."""
import pytest

from .util import delete_all_watches, new_mcp_token
from .test_mcp import _call, _url


@pytest.fixture(autouse=True)
def mcp_switched_on(client):
    client.application.config['DATASTORE'].data['settings']['application']['mcp_enabled'] = True


def test_mcp_add_tags_refuses_new_name_with_comma(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config['DATASTORE']
    datastore.data['settings']['application']['tags'].clear()
    api_key = new_mcp_token(client)
    watch = datastore.add_watch(url=_url('comma'), extras={'paused': True})

    result = _call(client, api_key, 'add_tags', watches=[watch], tags=['Sales, EU'])
    assert result.get('isError'), result
    assert 'comma' in result['content'][0]['text']
    assert not datastore.data['settings']['application']['tags']
    assert not datastore.data['watching'][watch].get('tags')

    # A group that has a comma from before can still be used by its name
    legacy = datastore.add_tag('Sales, US')
    result = _call(client, api_key, 'add_tags', watches=[watch], tags=['Sales, US'])
    assert not result.get('isError'), result
    assert datastore.data['watching'][watch]['tags'] == [legacy]

    datastore.data['settings']['application']['tags'].clear()
    delete_all_watches(client)

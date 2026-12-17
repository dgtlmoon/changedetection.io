#!/usr/bin/env python3

"""The processor_for_url hook: a plugin says which processor suits a URL that is being added"""

import pytest
from flask import url_for

from changedetectionio.pluggy_interface import plugin_manager
from changedetectionio.plugin_api import hookimpl

from .util import delete_all_watches


@pytest.fixture
def plugin(client, live_server):
    class Plugin:
        answer = 'restock_diff'
        asked = []

        @hookimpl
        def processor_for_url(self, url, datastore):
            self.asked.append(url)
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer if url.endswith('/shop.xml') else None

    plugin = Plugin()
    plugin_manager.register(plugin, name='processor-for-url-test')
    yield plugin
    plugin_manager.unregister(name='processor-for-url-test')
    delete_all_watches(client)


def _url(path):
    # Never checked, the watches are paused or it is only about how they are added
    return url_for('test_endpoint', _external=True).replace('/test-endpoint', path)


def _processors(client):
    return {w['url'].rpartition('/')[2]: w['processor'] for w in client.application.config['DATASTORE'].data['watching'].values()}


def test_the_form_asks(client, plugin, monkeypatch):
    ask = url_for('ui.ui_views.processor_for_url')
    assert client.get(ask, query_string={'url': _url('/shop.xml')}).json == {'processor': 'restock_diff'}
    assert client.get(ask, query_string={'url': _url('/other')}).json == {'processor': None}
    assert client.get(ask).json == {'processor': None}

    # One that isn't there, or a plugin that fails, is no opinion
    for bad in ('not_a_processor', ValueError('oops')):
        plugin.answer = bad
        assert client.get(ask, query_string={'url': _url('/shop.xml')}).json == {'processor': None}

    # The second page is only there with a browser
    from changedetectionio.blueprint.add_watch_ui import browser_config
    monkeypatch.setattr(browser_config, 'list_visual_browser_choices', lambda datastore: [('html_webdriver', 'Chrome')])
    for page in ('watchlist.index', 'add_watch_ui.add_watch_ui_index'):
        html = client.get(url_for(page)).data.decode()
        assert f'data-processor-for-url="{ask}"' in html and 'processor-for-url.js' in html


def test_what_somebody_chose_in_the_form_stays(client, plugin):
    client.post(url_for('ui.ui_views.form_quick_watch_add'), follow_redirects=True, data={
        'url': _url('/shop.xml'), 'tags': '', 'processor': 'text_json_diff', 'edit_and_watch_submit_button': 'Edit > Watch'})
    assert _processors(client) == {'shop.xml': 'text_json_diff'}


def test_api_without_a_processor(client, plugin):
    api_key = client.application.config['DATASTORE'].data['settings']['application'].get('api_access_token')

    def add(**what):
        res = client.post(url_for('createwatch'), json={'paused': True, **what}, headers={'x-api-key': api_key})
        assert res.status_code == 201, res.data
    add(url=_url('/shop.xml'))
    assert _processors(client) == {'shop.xml': 'restock_diff'}
    add(url=_url('/other'))
    assert _processors(client)['other'] == 'text_json_diff'

    delete_all_watches(client)
    add(url=_url('/shop.xml'), processor='text_json_diff')
    assert _processors(client) == {'shop.xml': 'text_json_diff'}


def test_import_left_on_the_default(client, plugin):
    urls = '\n'.join([_url('/shop.xml'), _url('/other')])
    client.post(url_for('imports.import_page'), data={'urls': urls, 'processor': 'text_json_diff'}, follow_redirects=True)
    assert _processors(client) == {'shop.xml': 'restock_diff', 'other': 'text_json_diff'}


def test_a_clone_stays_what_it_is(client, plugin):
    datastore = client.application.config['DATASTORE']
    uuid = datastore.add_watch(url=_url('/shop.xml'), extras={'paused': True, 'processor': 'text_json_diff'})
    asked = len(plugin.asked)
    clone = datastore.clone(uuid)
    assert datastore.data['watching'][clone]['processor'] == 'text_json_diff' and len(plugin.asked) == asked


def test_without_such_a_plugin(client, live_server):
    assert client.get(url_for('ui.ui_views.processor_for_url'), query_string={'url': _url('/shop.xml')}).json == {'processor': None}

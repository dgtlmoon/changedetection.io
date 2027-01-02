#!/usr/bin/env python3
"""Plugins can add tabs to the History and Preview page (watch_history_tabs)"""
import time

import pytest
from flask import url_for
from jinja2 import ChoiceLoader, DictLoader

from changedetectionio.plugin_api import hookimpl
from changedetectionio.pluggy_interface import plugin_manager
from changedetectionio.tests.util import delete_all_watches


@pytest.fixture
def pages(client, live_server):
    """tabs -> (difference page, preview page) with a plugin that adds these tabs"""
    app = client.application
    datastore = app.config['DATASTORE']
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True})
    watch = datastore.data['watching'][uuid]
    now = int(time.time())
    watch.save_history_blob('one', str(now - 200), 'a')
    watch.save_history_blob('two', str(now - 100), 'b')
    loader = app.jinja_env.loader
    app.jinja_env.loader = ChoiceLoader([loader, DictLoader({
        'tab_test/stats.html': '<p>{{ page }} of {{ uuid }}: {{ name }}</p>',
        'tab_test/broken.html': '{{ 1 / 0 }}',
    })])

    def get(tabs):
        class Plugin:
            @hookimpl
            def watch_history_tabs(self, watch, datastore, page):
                return tabs

        plugin_manager.register(Plugin(), name='tab-test')
        try:
            return [client.get(url_for(endpoint, uuid=uuid)) for endpoint in ('ui.ui_diff.diff_history_page', 'ui.ui_preview.preview_page')]
        finally:
            plugin_manager.unregister(name='tab-test')

    get.uuid = uuid
    yield get
    app.jinja_env.loader = loader
    delete_all_watches(client)


def _tab(**changes):
    return {'id': 'my-stats', 'label': 'Stats & more', 'template': 'tab_test/stats.html', 'context': {'name': '<b>x</b>'}, **changes}


def test_tab_is_on_both_pages(pages):
    for tabs in (_tab(), [_tab()]):
        for res, page in zip(pages(tabs), ('difference', 'preview'), strict=True):
            html = res.data.decode()
            assert '<li class="tab" id="my-stats-tab"><a href="#my-stats">Stats &amp; more</a></li>' in html
            # The template is HTML, its variables are not
            assert f'<div class="tab-pane-inner" id="my-stats"><p>{page} of {pages.uuid}: &lt;b&gt;x&lt;/b&gt;</p></div>' in html
            # Next to the screenshot
            assert html.index('id="screenshot-tab"') < html.index('id="my-stats-tab"')


def test_no_tab(pages):
    for nothing in (None, []):
        for res in pages(nothing):
            assert res.status_code == 200
            assert b'my-stats' not in res.data


@pytest.mark.parametrize('bad', [
    _tab(template='tab_test/broken.html'),
    _tab(template='tab_test/missing.html'),
    _tab(template=None),
    _tab(label=''),
    _tab(id='text'),
    _tab(id='"><script>'),
    _tab(id=None),
    'just text',
])
def test_a_bad_tab_does_not_break_the_page(pages, bad):
    for res in pages([bad, _tab(id='a-good-one')]):
        html = res.data.decode()
        assert res.status_code == 200
        assert 'id="a-good-one-tab"' in html
        assert 'Stats &amp; more' in html and html.count('Stats &amp; more') == 1

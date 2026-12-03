#!/usr/bin/env python3
"""The skin example plugin (example_plugins/ui/skin): register_skins offers a directory of skin files."""
import pytest
from flask import url_for

from .util import import_example_plugin


@pytest.fixture
def skin_plugin(live_server):
    from changedetectionio.pluggy_interface import plugin_manager

    plugin = import_example_plugin('ui/skin', 'cdio_example_skin')
    plugin_manager.register(plugin, 'cdio_example_skin')
    yield plugin
    plugin_manager.unregister(plugin)
    live_server.app.config['DATASTORE'].data['settings']['application']['ui']['skin'] = ''


def test_example_skin_plugin(client, live_server, measure_memory_usage, datastore_path, skin_plugin):
    # Offered in Settings, by the name in its file
    settings_page = client.get(url_for("settings.settings_page")).get_data(as_text=True)
    assert '<option value="example-high-contrast">High contrast (example)</option>' in settings_page

    # Not on any page until it is selected
    assert 'data-skin' not in client.get(url_for("watchlist.index")).get_data(as_text=True)

    live_server.app.config['DATASTORE'].data['settings']['application']['ui']['skin'] = 'example-high-contrast'
    assert 'data-skin="example-high-contrast"' in client.get(url_for("watchlist.index")).get_data(as_text=True)

    res = client.get(url_for('skin_css', skin_id='example-high-contrast'))
    assert res.status_code == 200
    assert b'html[data-skin="example-high-contrast"]{--common-round-border:2px}' in res.data
    assert b'[data-darkmode="true"]{--color-background-page:#000000' in res.data

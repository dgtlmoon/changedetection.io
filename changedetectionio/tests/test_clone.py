#!/usr/bin/env python3

import time
from flask import url_for
from .util import live_server_setup, wait_for_all_checks
import os


def test_clone_functionality(client, live_server, measure_memory_usage, datastore_path):

   #  live_server_setup(live_server) # Setup on conftest per function
    with open(os.path.join(datastore_path, "endpoint-content.txt"), "w") as f:
        f.write("<html><body>Some content</body></html>")

    test_url = url_for('test_endpoint', _external=True)

    # Add our URL to the import page
    uuid = client.application.config.get('DATASTORE').add_watch(url=test_url)
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    # So that we can be sure the same history doesnt carry over
    time.sleep(1)

    res = client.post(
        url_for("ui.form_clone", uuid="first"),
        follow_redirects=True
    )
    existing_uuids = set()

    for uuid, watch in live_server.app.config['DATASTORE'].data['watching'].items():
        new_uuids = set(watch.history.keys())
        duplicates = existing_uuids.intersection(new_uuids)
        assert len(duplicates) == 0
        existing_uuids.update(new_uuids)

    assert b"Cloned" in res.data


def test_clone_keeps_processor_config(client):
    from changedetectionio.processors import get_resolved_processor_config, save_processor_config

    datastore = client.application.config['DATASTORE']
    uuid = datastore.add_watch(url='http://localhost/kettle.html',
                               extras={'processor': 'restock_diff', 'paused': True})
    config = {'in_stock_processing': 'all_changes', 'price_change_min': 50.0,
              'price_change_threshold_percent': 5.0}
    assert save_processor_config(datastore, uuid, {'restock_diff': config})

    new_uuid = datastore.clone(uuid)
    assert new_uuid and new_uuid != uuid
    clone = datastore.data['watching'][new_uuid]
    assert clone['paused']
    assert clone['processor'] == 'restock_diff'
    assert get_resolved_processor_config(datastore, clone) == (config, 'watch')

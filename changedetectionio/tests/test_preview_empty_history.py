#!/usr/bin/env python3
"""A watch that has never produced a snapshot and has no error must still open its preview page.

Repro: add a watch and let its first fetch return 200 with empty content — nothing is stored as a snapshot
and no error is recorded. Opening the preview then rendered `versions[-1]` on an empty history list and
answered HTTP 500. It should show the existing "Preview unavailable" flash instead.
"""

from flask import url_for

from .util import delete_all_watches


def test_preview_of_watch_without_any_snapshot_or_error_does_not_crash(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))

    res = client.get(url_for('ui.ui_preview.preview_page', uuid=uuid))
    assert res.status_code == 200, f"preview returned {res.status_code} for a never-fetched watch"

    delete_all_watches(client)

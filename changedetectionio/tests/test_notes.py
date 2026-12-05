#!/usr/bin/env python3
"""A watch's own notes - saved from the edit page and the API, never shared"""

import json

from flask import url_for

from .util import delete_all_watches


def _save_notes(client, uuid, test_url, notes):
    return client.post(
        url_for("ui.ui_edit.edit_page", uuid=uuid),
        data={"url": test_url,
              "fetch_backend": "html_requests",
              "time_between_check_use_default": "y",
              "notes": notes},
        follow_redirects=True
    )


def test_watch_notes(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    test_url = url_for('test_endpoint', _external=True)
    # Paused, nothing here needs a check
    uuid = datastore.add_watch(url=test_url, extras={'paused': True})
    assert 'notes' not in datastore.data['watching'][uuid]

    res = _save_notes(client, uuid, test_url, "Buy 3 of these\nAlso sold at https://example.com/other")
    assert b"Updated watch." in res.data
    assert datastore.data['watching'][uuid].get('notes') == "Buy 3 of these\nAlso sold at https://example.com/other"
    res = client.get(url_for("ui.ui_edit.edit_page", uuid=uuid))
    assert b'Also sold at https://example.com/other</textarea>' in res.data

    # Text, never markup
    _save_notes(client, uuid, test_url, "<script>alert(1)</script>")
    res = client.get(url_for("ui.ui_edit.edit_page", uuid=uuid))
    assert b'&lt;script&gt;alert(1)&lt;/script&gt;</textarea>' in res.data
    assert b'<script>alert(1)</script>' not in res.data

    # Too long is refused, what was there stays
    res = _save_notes(client, uuid, test_url, "x" * 5001)
    assert b"Updated watch." not in res.data
    assert datastore.data['watching'][uuid].get('notes') == "<script>alert(1)</script>"

    # Emptied, the watch no longer carries the key
    res = _save_notes(client, uuid, test_url, "   ")
    assert b"Updated watch." in res.data
    assert 'notes' not in datastore.data['watching'][uuid]

    # The API
    api_key = datastore.data['settings']['application'].get('api_access_token')
    headers = {'content-type': 'application/json', 'x-api-key': api_key}
    res = client.put(url_for("watch", uuid=uuid), headers=headers, data=json.dumps({"notes": "From the API"}))
    assert res.status_code == 200
    res = client.get(url_for("watch", uuid=uuid), headers=headers)
    assert res.json.get('notes') == "From the API"
    res = client.put(url_for("watch", uuid=uuid), headers=headers, data=json.dumps({"notes": "x" * 5001}))
    assert res.status_code == 400

    delete_all_watches(client)


def test_watch_notes_are_not_shared(client, live_server, measure_memory_usage, datastore_path, mocker):
    datastore = client.application.config.get('DATASTORE')
    datastore.data['settings']['application']['ui']['use_share_watch'] = True
    test_url = url_for('test_endpoint', _external=True)
    uuid = datastore.add_watch(url=test_url, extras={'paused': True, 'title': 'Shared title', 'notes': 'My own notes'})

    share_request = mocker.patch('requests.request')
    share_request.return_value.json.return_value = {'share_key': 'abc123'}
    client.post(url_for("ui.form_share_put_watch", uuid=uuid), follow_redirects=True)

    shared = json.loads(share_request.call_args.kwargs['data']['watch'])
    assert shared.get('title') == 'Shared title'
    assert 'notes' not in shared

    delete_all_watches(client)

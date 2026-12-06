#!/usr/bin/env python3
"""Stats tab - checks with an error, and the success rate of the latest checks"""

import json
import os

from flask import url_for

from .util import delete_all_watches, wait_for_all_checks


def test_check_error_count_and_success_rate(client, live_server, measure_memory_usage, datastore_path):
    with open(os.path.join(datastore_path, "endpoint-content.txt"), "w") as f:
        f.write("<html><body>Some content</body></html>")

    datastore = client.application.config.get('DATASTORE')
    ok_url = url_for('test_endpoint', _external=True)
    uuid = datastore.add_watch(url=ok_url, extras={'fetch_backend': 'html_requests'})

    def check(url):
        datastore.data['watching'][uuid]['url'] = url
        client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
        wait_for_all_checks(client)

    # The first check is fine, then the page is gone for one check, then it is back
    wait_for_all_checks(client)
    check(url_for('test_endpoint', status_code=404, _external=True))
    assert 'Page not found' in datastore.data['watching'][uuid].get('last_error')
    check(ok_url)

    watch = datastore.data['watching'][uuid]
    assert not watch.get('last_error')
    assert watch.get('check_count') == 3
    assert watch.get('check_error_count') == 1
    assert watch.recent_checks == [False, True, False]

    res = client.get(url_for("ui.ui_edit.edit_page", uuid=uuid))
    assert b'Checks with an error' in res.data
    assert b'67% of the last 3 checks' in res.data
    assert res.data.count(b'class="recent-check"') == 2
    assert res.data.count(b'class="recent-check error"') == 1

    # The API shows them, and they are read-only: sent back they are ignored, not refused
    api_key = datastore.data['settings']['application'].get('api_access_token')
    headers = {'content-type': 'application/json', 'x-api-key': api_key}
    res = client.get(url_for("watch", uuid=uuid), headers=headers)
    assert res.json.get('check_error_count') == 1
    assert res.json.get('recent_checks_bits') == 0b1010
    res = client.put(url_for("watch", uuid=uuid), headers=headers,
                     data=json.dumps({'title': 'Stats', 'check_error_count': 0, 'recent_checks_bits': 1}))
    assert res.status_code == 200
    assert datastore.data['watching'][uuid].get('title') == 'Stats'
    assert datastore.data['watching'][uuid].get('check_error_count') == 1
    assert datastore.data['watching'][uuid].get('recent_checks_bits') == 0b1010

    # Clearing the history starts the stats again, like the check count
    # (paused, or the scheduler would check it again at once, it was never checked after a clear)
    datastore.data['watching'][uuid]['paused'] = True
    client.post(url_for("ui.clear_watch_history", uuid=uuid), follow_redirects=True)
    watch = datastore.data['watching'][uuid]
    assert 'check_error_count' not in watch
    assert watch.recent_checks == []
    res = client.get(url_for("ui.ui_edit.edit_page", uuid=uuid))
    assert b'Checks with an error' not in res.data

    delete_all_watches(client)

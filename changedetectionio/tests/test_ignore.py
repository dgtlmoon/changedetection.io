#!/usr/bin/env python3

import time
from flask import url_for
from .util import live_server_setup, wait_for_all_checks, delete_all_watches, get_UUID_for_tag_name
from changedetectionio import html_tools
from . util import  extract_UUID_from_client
import os

def set_original_ignore_response(datastore_path):
    test_return_data = """<html>
       <body>
     Some initial text<br>
     <p>Which is across multiple lines</p>
     <br>
     So let's see what happens.  <br>
     <p>oh yeah 456</p>
     </body>
     </html>

    """

    with open(os.path.join(datastore_path, "endpoint-content.txt"), "w") as f:
        f.write(test_return_data)


def test_ignore(client, live_server, measure_memory_usage, datastore_path):
   #  live_server_setup(live_server) # Setup on conftest per function
    set_original_ignore_response(datastore_path)
    test_url = url_for('test_endpoint', _external=True)
    uuid = client.application.config.get('DATASTORE').add_watch(url=test_url)
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)

    # Give the thread time to pick it up
    wait_for_all_checks(client)
    uuid = next(iter(live_server.app.config['DATASTORE'].data['watching']))
    # use the highlighter endpoint
    res = client.post(
        url_for("ui.ui_edit.highlight_submit_ignore_url", uuid=uuid),
        data={"mode": 'digit-regex', 'selection': 'oh yeah 123'},
        follow_redirects=True
    )

    res = client.get(url_for("ui.ui_edit.edit_page", uuid=uuid))
    # should be a regex now
    assert b'/oh\ yeah\ \d+/' in res.data

    # Should return a link
    assert b'href' in res.data

    # It should not be in the preview anymore
    res = client.get(url_for("ui.ui_preview.preview_page", uuid=uuid))
    assert b'<div class="ignored">oh yeah 456' not in res.data

    # Should be in base.html
    assert b'csrftoken' in res.data


def test_strip_ignore_lines(client, live_server, measure_memory_usage, datastore_path):
   #  live_server_setup(live_server) # Setup on conftest per function
    set_original_ignore_response(datastore_path)


    # Goto the settings page, add our ignore text
    res = client.post(
        url_for("settings.settings_page"),
        data={
            "requests-time_between_check-minutes": 180,
            "application-ignore_whitespace": "y",
            "application-strip_ignored_lines": "y",
            "application-global_ignore_text": "Which is across multiple",
            'application-fetch_backend': "html_requests"
        },
        follow_redirects=True
    )
    assert b"Settings updated." in res.data

    test_url = url_for('test_endpoint', _external=True)
    uuid = client.application.config.get('DATASTORE').add_watch(url=test_url)
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)

    # Give the thread time to pick it up
    wait_for_all_checks(client)
    uuid = next(iter(live_server.app.config['DATASTORE'].data['watching']))

    # It should not be in the preview anymore
    res = client.get(url_for("ui.ui_preview.preview_page", uuid=uuid))
    assert b'<div class="ignored">' not in res.data
    assert b'Which is across multiple' not in res.data


def test_strip_ignore_lines_from_group(client, live_server, measure_memory_usage, datastore_path):
    """A watch left on "Main settings" follows its group's "Strip ignored lines", as it follows the group's ignore text"""
    from changedetectionio.processors.text_json_diff.processor import FilterConfig
    set_original_ignore_response(datastore_path)
    datastore = client.application.config.get('DATASTORE')

    res = client.post(url_for("tags.form_tag_add"), data={"name": "strip-group"}, follow_redirects=True)
    assert b"Tag added" in res.data
    tag_uuid = get_UUID_for_tag_name(client, name="strip-group")
    res = client.post(
        url_for("tags.form_tag_edit_submit", uuid=tag_uuid),
        data={"name": "strip-group",
              "ignore_text": "Which is across multiple",
              "strip_ignored_lines": "true"},
        follow_redirects=True
    )
    assert b"Updated" in res.data
    assert datastore.data['settings']['application']['tags'][tag_uuid].get('strip_ignored_lines') is True

    test_url = url_for('test_endpoint', _external=True)
    uuid = datastore.add_watch(url=test_url, tag_uuids=[tag_uuid])
    assert datastore.data['watching'][uuid].get('strip_ignored_lines') is None
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    res = client.get(url_for("ui.ui_preview.preview_page", uuid=uuid))
    assert b'oh yeah 456' in res.data
    assert b'Which is across multiple' not in res.data

    # The watch's own setting still wins over its group's
    watch = datastore.data['watching'][uuid]
    group_hash = FilterConfig(watch, datastore).get_filter_config_hash()
    watch['strip_ignored_lines'] = False
    assert FilterConfig(watch, datastore).strip_ignored_lines is False
    # A different effective setting must not reuse the "nothing changed" shortcut
    assert FilterConfig(watch, datastore).get_filter_config_hash() != group_hash
    delete_all_watches(client)

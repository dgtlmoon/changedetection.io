#!/usr/bin/env python3
"""Test suite for the render/not render anchor tag content functionality"""

import time
from flask import url_for
from .util import live_server_setup, wait_for_all_checks, delete_all_watches
import os


def set_original_ignore_response(datastore_path):
    test_return_data = """<html>
       <body>
     Some initial text<br>
     <a href="/original_link"> Some More Text </a>
     <br>
     So let's see what happens.  <br>
     </body>
     </html>
    """

    with open(os.path.join(datastore_path, "endpoint-content.txt"), "w") as f:
        f.write(test_return_data)


# Should be the same as set_original_ignore_response(datastore_path=datastore_path) but with a different
# link
def set_modified_ignore_response(datastore_path):
    test_return_data = """<html>
       <body>
     Some initial text<br>
     <a href="/modified_link"> Some More Text </a>
     <br>
     So let's see what happens.  <br>
     </body>
     </html>
    """

    with open(os.path.join(datastore_path, "endpoint-content.txt"), "w") as f:
        f.write(test_return_data)

def test_render_anchor_tag_content_true(client, live_server, measure_memory_usage, datastore_path):
    """Testing that the link changes are detected when
    render_anchor_tag_content setting is set to true"""

    # Give the endpoint time to spin up
    time.sleep(1)

    # set original html text
    set_original_ignore_response(datastore_path=datastore_path)

    # Goto the settings page, choose to ignore links (dont select/send "application-render_anchor_tag_content")
    res = client.post(
        url_for("settings.settings_page"),
        data={
            "requests-time_between_check-minutes": 180,
            "application-fetch_backend": "html_requests",
        },
        follow_redirects=True,
    )
    assert b"Settings updated." in res.data

    # Add our URL to the import page
    test_url = url_for("test_endpoint", _external=True)
    res = client.post(
        url_for("imports.import_page"), data={"urls": test_url},
        follow_redirects=True
    )
    assert b"1 Imported" in res.data

    wait_for_all_checks(client)
    # Trigger a check
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)

    # set a new html text with a modified link
    set_modified_ignore_response(datastore_path=datastore_path)
    wait_for_all_checks(client)

    # Trigger a check
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)

    wait_for_all_checks(client)

    # We should not see the rendered anchor tag
    res = client.get(url_for("ui.ui_preview.preview_page", uuid="first"))
    assert '(/modified_link)' not in res.data.decode()

    # Goto the settings page, ENABLE render anchor tag
    res = client.post(
        url_for("settings.settings_page"),
        data={
            "requests-time_between_check-minutes": 180,
            "application-render_anchor_tag_content": "true",
            "application-fetch_backend": "html_requests",
        },
        follow_redirects=True,
    )
    assert b"Settings updated." in res.data

    # Trigger a check
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)

    # Give the thread time to pick it up
    wait_for_all_checks(client)



    # check that the anchor tag content is rendered
    res = client.get(url_for("ui.ui_preview.preview_page", uuid="first"))
    assert '(/modified_link)' in res.data.decode()

    # since the link has changed, and we chose to render anchor tag content,
    # we should detect a change (new 'has-unread-changes' class)
    res = client.get(url_for("watchlist.index"))
    assert b'has-unread-changes' in res.data
    assert b"/test-endpoint" in res.data

    # Cleanup everything
    delete_all_watches(client)


def test_render_anchor_tag_content_per_watch(client, live_server, measure_memory_usage, datastore_path):
    """A watch can render anchor tag content itself, or not, whatever the system setting says.
    Left on "Main settings" (None) it follows the system setting."""
    import json

    set_original_ignore_response(datastore_path=datastore_path)
    datastore = client.application.config.get('DATASTORE')
    test_url = url_for("test_endpoint", _external=True)
    uuid = datastore.add_watch(url=test_url, extras={'fetch_backend': 'html_requests'})
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    def edit_watch(render_anchor_tag_content):
        res = client.post(
            url_for("ui.ui_edit.edit_page", uuid=uuid),
            data={"url": test_url,
                  "fetch_backend": "html_requests",
                  "time_between_check_use_default": "y",
                  "render_anchor_tag_content": render_anchor_tag_content},
            follow_redirects=True
        )
        assert b"Updated watch." in res.data
        # Saving the edit page queues a recheck
        wait_for_all_checks(client)

    def preview_text():
        return client.get(url_for("ui.ui_preview.preview_page", uuid=uuid)).data.decode()

    # System setting off (the default), the watch has no choice of its own
    assert datastore.data['settings']['application'].get('render_anchor_tag_content') is False
    assert datastore.data['watching'][uuid].get('render_anchor_tag_content') is None
    assert '(/original_link)' not in preview_text()

    # The watch renders links while the system setting stays off
    edit_watch("true")
    assert datastore.data['watching'][uuid].get('render_anchor_tag_content') is True
    assert '(/original_link)' in preview_text()
    res = client.get(url_for("ui.ui_edit.edit_page", uuid=uuid))
    assert b'name="render_anchor_tag_content" value="true" id="render_anchor_tag_content_true" checked' in res.data

    # So a link that points somewhere else is a change for this watch (a snapshot is only saved on a change)
    history_n = datastore.data['watching'][uuid].history_n
    set_modified_ignore_response(datastore_path=datastore_path)
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)
    assert datastore.data['watching'][uuid].history_n == history_n + 1
    assert '(/modified_link)' in preview_text()

    # The system setting on, the watch says no
    datastore.data['settings']['application']['render_anchor_tag_content'] = True
    edit_watch("false")
    assert datastore.data['watching'][uuid].get('render_anchor_tag_content') is False
    assert '(/modified_link)' not in preview_text()

    # The live preview on the edit page uses the choice on the form before it is saved
    res = client.post(
        url_for("ui.ui_edit.watch_get_preview_rendered", uuid=uuid),
        data={"url": test_url, "fetch_backend": "html_requests", "render_anchor_tag_content": "true"},
    )
    assert '(/modified_link)' in json.loads(res.data.decode('utf-8')).get('after_filter')

    # "Main settings" follows the system setting again, which is on
    edit_watch("none")
    assert datastore.data['watching'][uuid].get('render_anchor_tag_content') is None
    assert '(/modified_link)' in preview_text()

    delete_all_watches(client)


def test_render_anchor_tag_content_per_watch_api(client, live_server, measure_memory_usage, datastore_path):
    """The watch's own render_anchor_tag_content can be set and cleared through the API."""
    import json

    api_key = live_server.app.config['DATASTORE'].data['settings']['application'].get('api_access_token')
    headers = {'content-type': 'application/json', 'x-api-key': api_key}
    res = client.post(
        url_for("createwatch"),
        data=json.dumps({"url": url_for("test_endpoint", _external=True), "render_anchor_tag_content": True}),
        headers=headers,
    )
    assert res.status_code == 201
    uuid = res.json.get('uuid')

    res = client.get(url_for("watch", uuid=uuid), headers=headers)
    assert res.json.get('render_anchor_tag_content') is True

    # null goes back to the system setting
    res = client.put(url_for("watch", uuid=uuid), data=json.dumps({"render_anchor_tag_content": None}), headers=headers)
    assert res.status_code == 200
    res = client.get(url_for("watch", uuid=uuid), headers=headers)
    assert res.json.get('render_anchor_tag_content') is None

    res = client.put(url_for("watch", uuid=uuid), data=json.dumps({"render_anchor_tag_content": "yes"}), headers=headers)
    assert res.status_code == 400

    delete_all_watches(client)

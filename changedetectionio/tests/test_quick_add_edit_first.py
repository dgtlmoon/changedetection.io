#!/usr/bin/env python3
"""The form above the watch list has two buttons: "Watch" adds the page and checks it, "Edit first, then watch"
adds it paused and opens its settings."""

from flask import url_for

from .util import delete_all_watches


def test_watch_list_form_has_watch_and_edit_first_buttons(client, live_server, measure_memory_usage, datastore_path):
    res = client.get(url_for("watchlist.index"))
    html = res.data.decode()
    form = html[html.index('id="new-watch-form"'):html.index('</form>', html.index('id="new-watch-form"'))]

    assert 'id="add-watch-go"' in form and 'name="watch_submit_button"' in form
    assert 'id="add-watch-edit-first"' in form and 'name="edit_and_watch_submit_button"' in form
    # In full, and in short for a screen that is not wide
    assert 'Edit first, then watch' in form and 'Edit &gt; Watch' in form
    # "Watch" is the first of the two: Enter in the address field is "Watch"
    assert form.index('id="add-watch-go"') < form.index('id="add-watch-edit-first"')


def test_edit_first_adds_paused_and_opens_the_settings(client, live_server, measure_memory_usage, datastore_path):
    datastore = live_server.app.config['DATASTORE']
    test_url = url_for('test_endpoint', _external=True)

    res = client.post(url_for("ui.ui_views.form_quick_watch_add"),
                      data={"url": test_url, "tags": "", "edit_and_watch_submit_button": "1"})
    uuid = next(iter(datastore.data['watching']))
    assert res.status_code == 302
    assert url_for("ui.ui_edit.edit_page", uuid=uuid, _external=False) in res.location and 'unpause_on_save=1' in res.location
    assert datastore.data['watching'][uuid]['paused'], "Not checked before its settings are saved"
    delete_all_watches(client)

    res = client.post(url_for("ui.ui_views.form_quick_watch_add"),
                      data={"url": test_url, "tags": "", "watch_submit_button": "1"})
    uuid = next(iter(datastore.data['watching']))
    assert res.status_code == 302 and '/edit/' not in res.location
    assert not datastore.data['watching'][uuid]['paused']
    delete_all_watches(client)

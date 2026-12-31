#!/usr/bin/env python3
"""The form above the groups list has two buttons: "Add" adds the group and stays on the list, "Add & Edit" opens
the new group's settings."""

from flask import url_for


def _groups(live_server):
    return live_server.app.config['DATASTORE'].data['settings']['application']['tags']


def test_groups_list_form_has_add_and_add_edit_buttons(client, live_server, measure_memory_usage, datastore_path):
    html = client.get(url_for("tags.tags_overview_page")).get_data(as_text=True)
    form = html[html.index('id="new-watch-form"'):html.index('</form>', html.index('id="new-watch-form"'))]

    assert 'name="add_and_edit_submit_button"' in form and 'Add &amp; Edit' in form
    # "Add" is the first of the two: Enter in the name field is "Add"
    assert form.index('id="add-group-go"') < form.index('id="add-group-edit"')


def test_add_and_edit_opens_the_new_group(client, live_server, measure_memory_usage, datastore_path):
    add_url = url_for("tags.form_tag_add")
    list_url = url_for("tags.tags_overview_page", _external=False)

    res = client.post(add_url, data={"name": "Just added", "add_submit_button": "1"})
    assert res.status_code == 302 and res.location.endswith(list_url)

    res = client.post(add_url, data={"name": "Edit me", "add_and_edit_submit_button": "1"})
    uuid = next(uuid for uuid, tag in _groups(live_server).items() if tag['title'] == 'Edit me')
    assert res.status_code == 302 and res.location.endswith(url_for("tags.form_tag_edit", uuid=uuid, _external=False))

    res = client.get(res.location)
    assert res.status_code == 200
    assert b'Tag added' in res.data and b'value="Edit me"' in res.data

    # Nothing was added, so there is nothing to edit: the list again, with the reason
    for name, reason in (("Edit me", b'already exists'), ("One, two", b'cannot have a comma')):
        res = client.post(add_url, data={"name": name, "add_and_edit_submit_button": "1"})
        assert res.status_code == 302 and res.location.endswith(list_url)
        assert reason in client.get(res.location).data
    assert len(_groups(live_server)) == 2

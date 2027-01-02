#!/usr/bin/env python3
from flask import url_for


def test_edit_page_says_what_the_system_default_interval_is(client, live_server, measure_memory_usage, datastore_path):
    """The checkbox that switches a watch to the system default interval says what that interval is, and each
    interval field has its unit after it in the markup (shown under it)."""
    datastore = live_server.app.config['DATASTORE']
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True})

    datastore.data['settings']['requests']['time_between_check'] = {'weeks': None, 'days': None, 'hours': 3, 'minutes': None, 'seconds': None}
    page = client.get(url_for('ui.ui_edit.edit_page', uuid=uuid)).get_data(as_text=True)
    assert 'Use the system default instead' in page
    assert '(every 3 hours)' in page

    # The number field first, then its unit
    hours = page.split('id="time_between_check-hours"')[1]
    assert hours.index('<label for="time_between_check-hours">Hours</label>') < hours.index('id="time_between_check-minutes"')

    # Follows the system setting
    datastore.data['settings']['requests']['time_between_check'] = {'weeks': None, 'days': 1, 'hours': None, 'minutes': 30, 'seconds': None}
    page = client.get(url_for('ui.ui_edit.edit_page', uuid=uuid)).get_data(as_text=True)
    assert '(every 1 day, 30 minutes)' in page

    client.post(url_for("ui.form_delete", uuid="all"), follow_redirects=True)

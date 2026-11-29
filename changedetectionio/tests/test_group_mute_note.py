#!/usr/bin/env python3
"""Muting or unmuting a group on the groups page says what that does."""

from flask import url_for


def test_group_mute_says_what_it_does(client, live_server, measure_memory_usage, datastore_path):
    datastore = live_server.app.config['DATASTORE']
    uuid = datastore.add_tag(title='Quiet group')
    tag = datastore.data['settings']['application']['tags'][uuid]

    res = client.post(url_for('tags.mute', uuid=uuid), follow_redirects=True)
    assert tag['notification_muted']
    assert b"Group &#39;Quiet group&#39; is muted" in res.data or b"Group 'Quiet group' is muted" in res.data
    assert b"still send with their own or the system notification settings" in res.data

    res = client.post(url_for('tags.mute', uuid=uuid), follow_redirects=True)
    assert not tag['notification_muted']
    assert b"is unmuted, its notification settings are used again" in res.data

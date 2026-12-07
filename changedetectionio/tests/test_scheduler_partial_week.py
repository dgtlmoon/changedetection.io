#!/usr/bin/env python3

"""
A weekly schedule that names only some days must skip the other days, not raise.

The REST API accepts a `time_schedule_limit` that leaves days out (the OpenAPI
DaySchedule properties are optional), and the UI sends every day. But
is_within_schedule() did time_schedule_limit.get(today).get('enabled'), so a day
the schedule did not mention raised AttributeError. The ticker and the edit page
both catch it and skip the watch, which made the omission look like a broken
timezone: a misleading "error handling timezone" line on every scheduler pass.
"""

import json
import unittest.mock

import arrow
from flask import url_for

from changedetectionio import time_handler

from .util import set_original_response


MONDAY_ONLY = {
    'enabled': True,
    'monday': {
        'enabled': True,
        'start_time': '00:00',
        'duration': {'hours': '24', 'minutes': '00'},
    },
}


def test_api_partial_schedule_does_not_raise_on_a_day_it_omits(
        client, live_server, measure_memory_usage, datastore_path):
    set_original_response(datastore_path=datastore_path)
    datastore = live_server.app.config['DATASTORE']
    api_key = datastore.data['settings']['application'].get('api_access_token')
    test_url = url_for('test_endpoint', _external=True)

    res = client.post(
        url_for("createwatch"),
        headers={'x-api-key': api_key, 'content-type': 'application/json'},
        data=json.dumps({'url': test_url, 'time_schedule_limit': MONDAY_ONLY}),
    )
    assert res.status_code == 201, res.data
    stored = datastore.data['watching'][res.json['uuid']]['time_schedule_limit']

    # Tuesday is not in the schedule, so this watch is outside its window then.
    tuesday = arrow.get('2024-01-02 12:00:00', 'YYYY-MM-DD HH:mm:ss').replace(tzinfo='UTC')
    with unittest.mock.patch('arrow.now', return_value=tuesday):
        assert time_handler.is_within_schedule(stored, default_tz='UTC') is False

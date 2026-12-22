#!/usr/bin/env python3

"""
What the REST API accepts for a weekly schedule.

The edit form always saves a start time and both duration dropdowns for a day, so a stored day
was always complete. The API has to hold a day to the same rule, a day that is missing one of
them is refused with a 400 that names it. Leaving out whole days is fine: no checks run on a
day the schedule does not name (covered in unit/test_time_handler.py).
"""

import json

import pytest
from flask import url_for

from .util import set_original_response


WHOLE_DAY = {'enabled': True, 'start_time': '00:00', 'duration': {'hours': '24', 'minutes': '0'}}

# The day sent, and what the error has to name
INCOMPLETE_DAYS = [
    ({'enabled': True}, ['start_time', 'duration']),
    ({'enabled': True, 'start_time': '09:00'}, ['duration']),
    ({'enabled': True, 'duration': {'hours': '2', 'minutes': '0'}}, ['start_time']),
    ({'enabled': True, 'start_time': '09:00', 'duration': {'hours': '2'}}, ['minutes']),
    ({'enabled': True, 'start_time': '09:00', 'duration': {'minutes': '30'}}, ['hours']),
]


def _api_headers(live_server):
    api_key = live_server.app.config['DATASTORE'].data['settings']['application'].get('api_access_token')
    return {'x-api-key': api_key, 'content-type': 'application/json'}


def test_api_accepts_a_schedule_that_leaves_out_days(client, live_server, measure_memory_usage, datastore_path):
    set_original_response(datastore_path=datastore_path)
    schedule = {'enabled': True, 'monday': WHOLE_DAY}

    res = client.post(
        url_for("createwatch"),
        headers=_api_headers(live_server),
        data=json.dumps({'url': url_for('test_endpoint', _external=True), 'time_schedule_limit': schedule}),
    )
    assert res.status_code == 201, res.data

    stored = live_server.app.config['DATASTORE'].data['watching'][res.json['uuid']]['time_schedule_limit']
    assert dict(stored) == schedule


@pytest.mark.parametrize("day, named_in_error", INCOMPLETE_DAYS)
def test_api_refuses_a_day_with_a_missing_value(client, live_server, measure_memory_usage, datastore_path,
                                                day, named_in_error):
    set_original_response(datastore_path=datastore_path)
    datastore = live_server.app.config['DATASTORE']
    test_url = url_for('test_endpoint', _external=True)
    schedule = {'enabled': True, 'monday': day}

    # Creating a watch
    res = client.post(
        url_for("createwatch"),
        headers=_api_headers(live_server),
        data=json.dumps({'url': test_url, 'time_schedule_limit': schedule}),
    )
    assert res.status_code == 400, res.data
    for name in named_in_error:
        assert name in res.get_data(as_text=True)
    assert not datastore.data['watching'], "Nothing was created"

    # And updating one
    uuid = datastore.add_watch(url=test_url)
    before = dict(datastore.data['watching'][uuid]['time_schedule_limit'])
    res = client.put(
        url_for("watch", uuid=uuid),
        headers=_api_headers(live_server),
        data=json.dumps({'time_schedule_limit': schedule}),
    )
    assert res.status_code == 400, res.data
    for name in named_in_error:
        assert name in res.get_data(as_text=True)
    assert dict(datastore.data['watching'][uuid]['time_schedule_limit']) == before

#!/usr/bin/env python3

"""
The REST API accepts a weekly schedule that leaves parts out.

In the API a `time_schedule_limit` does not have to name all seven days, and a day does not
have to carry a start time or a duration, whereas the UI always sends all of it. This checks
only that such a schedule is accepted and stored as it was sent: what the scheduler makes of
the parts left out is covered in unit/test_time_handler.py.
"""

import json

from flask import url_for

from .util import set_original_response


PARTIAL_SCHEDULE = {
    'enabled': True,
    # No start time and no duration
    'monday': {'enabled': True},
    # No duration
    'tuesday': {'enabled': True, 'start_time': '09:00'},
    # No start time and no minutes
    'wednesday': {'enabled': True, 'duration': {'hours': '2'}},
    # No start time and no hours
    'thursday': {'enabled': True, 'duration': {'minutes': '30'}},
    # Friday to Sunday are not named at all
}


def test_api_accepts_a_partial_schedule(client, live_server, measure_memory_usage, datastore_path):
    set_original_response(datastore_path=datastore_path)
    datastore = live_server.app.config['DATASTORE']
    api_key = datastore.data['settings']['application'].get('api_access_token')
    test_url = url_for('test_endpoint', _external=True)

    res = client.post(
        url_for("createwatch"),
        headers={'x-api-key': api_key, 'content-type': 'application/json'},
        data=json.dumps({'url': test_url, 'time_schedule_limit': PARTIAL_SCHEDULE}),
    )
    assert res.status_code == 201, res.data

    stored = datastore.data['watching'][res.json['uuid']]['time_schedule_limit']
    assert dict(stored) == PARTIAL_SCHEDULE

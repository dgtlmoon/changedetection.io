#!/usr/bin/env python3
"""Lowering the number of workers (Settings) while there are checks to do"""

import time

from flask import url_for

from changedetectionio import worker_pool

from .util import delete_all_watches, wait_for_all_checks


def _add(client, count, query=''):
    # Paused, so that the scheduler does not queue them again and hide a check that got lost
    datastore = client.application.config.get('DATASTORE')
    return [datastore.data['watching'][datastore.add_watch(url=f"{url_for('test_endpoint', _external=True)}?content=hello&id={i}{query}",
                                                           extras={'paused': True, 'fetch_backend': 'html_requests'})] for i in range(count)]


def _recheck(client, watches):
    for watch in watches:
        client.post(url_for("ui.form_watch_checknow", uuid=watch['uuid']))


def test_no_check_is_lost_right_after_there_are_fewer_workers(client, live_server, measure_memory_usage, datastore_path):
    """A removed worker was still waiting for something in the queue, it took a check and never did it"""
    client.application.set_workers(8)
    watches = _add(client, 6)
    time.sleep(1.5)  # All are waiting for something to do
    client.application.set_workers(1)
    _recheck(client, watches)
    wait_for_all_checks(client)

    assert [w.history_n for w in watches] == [1] * len(watches)
    assert worker_pool.get_worker_count() == 1
    delete_all_watches(client)


def test_a_removed_worker_finishes_its_check(client, live_server, measure_memory_usage, datastore_path):
    client.application.set_workers(4)
    watches = _add(client, 4, query='&delay=3')
    _recheck(client, watches)
    deadline = time.time() + 10
    while len(worker_pool.get_running_uuids()) < 4 and time.time() < deadline:
        time.sleep(0.05)
    assert len(worker_pool.get_running_uuids()) == 4
    client.application.set_workers(1)

    deadline = time.time() + 15
    while worker_pool.get_running_uuids() and time.time() < deadline:
        time.sleep(0.2)
    assert not worker_pool.get_running_uuids(), "None is left as being checked"
    assert [w.history_n for w in watches] == [1] * len(watches)
    delete_all_watches(client)


def test_cancelling_the_check_of_a_removed_worker_adds_no_worker(client, live_server, measure_memory_usage, datastore_path):
    from changedetectionio.flask_app import app, notification_q, update_q
    datastore = client.application.config.get('DATASTORE')

    client.application.set_workers(3)
    watches = _add(client, 3, query='&delay=4')
    _recheck(client, watches)
    deadline = time.time() + 10
    while len(worker_pool.get_running_uuids()) < 3 and time.time() < deadline:
        time.sleep(0.05)
    client.application.set_workers(1)

    stays = worker_pool.worker_threads[0].worker_id
    uuid = next(u for u, worker_id in worker_pool.currently_processing_uuids.items() if worker_id != stays)
    result = worker_pool.cancel_running_uuid(uuid, update_q, notification_q, app, datastore)
    assert result['cancelled'] and not result['replaced'] and worker_pool.get_worker_count() == 1
    assert uuid not in worker_pool.get_running_uuids()

    wait_for_all_checks(client)
    assert {w['uuid']: w.history_n for w in watches} == {w['uuid']: 0 if w['uuid'] == uuid else 1 for w in watches}
    delete_all_watches(client)

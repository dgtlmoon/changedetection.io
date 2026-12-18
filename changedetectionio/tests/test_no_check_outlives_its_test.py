#!/usr/bin/env python3
"""A check that a test leaves running must not write anything once that test is over.

It used to: the check finished after the test's files were removed, saved its watch again, and the next test on
that worker started with a watch it never added.
"""
import time

from flask import url_for

from changedetectionio import worker_pool
from changedetectionio.tests.conftest import stop_workers_still_checking
from changedetectionio.tests.util import wait_for_all_checks


def test_a_check_still_running_is_stopped_and_saves_nothing(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    workers_before = worker_pool.get_worker_count()

    # Slow enough that the check is still fetching when it gets stopped
    uuid = datastore.add_watch(url=url_for('test_endpoint', delay=3, _external=True))
    client.get(url_for("ui.form_watch_checknow"), follow_redirects=True)

    deadline = time.time() + 10
    while uuid not in worker_pool.get_running_uuids() and time.time() < deadline:
        time.sleep(0.05)
    assert uuid in worker_pool.get_running_uuids(), "The check never started"

    assert stop_workers_still_checking(client.application, datastore) == [uuid]

    assert worker_pool.get_running_uuids() == []
    assert worker_pool.get_worker_count() == workers_before, "The stopped worker should have been replaced"

    # Well past when the fetch answers. The watch is still there to be saved to, so a check that was still alive
    # would have recorded its result by now
    time.sleep(4.5)
    # (not 'last_checked', that one is stamped when a check starts)
    assert not datastore.data['watching'][uuid].history_n, "The stopped check still saved a snapshot"
    assert not datastore.data['watching'][uuid].get('fetch_time'), "The stopped check still saved its result"

    # The worker that took its place does checks
    uuid2 = datastore.add_watch(url=url_for('test_endpoint', _external=True))
    client.get(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)
    assert datastore.data['watching'][uuid2]['last_checked'], "The replacement worker did not check the new watch"


def test_nothing_is_stopped_when_no_check_is_running(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    workers = list(worker_pool.worker_threads)

    assert stop_workers_still_checking(client.application, datastore) == []
    assert worker_pool.worker_threads == workers, "Idle workers should be left alone"

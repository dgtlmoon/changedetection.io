#!/usr/bin/env python3
"""A check that a test leaves running must be over before that test's files are removed.

It used not to be: the check finished after the files were gone, saved its watch again, and the next test on
that worker started with a watch it never added.
"""
import time

from flask import url_for

from changedetectionio import worker_pool
from changedetectionio.tests.conftest import wait_for_running_checks


def _start_slow_check(client, datastore, delay):
    uuid = datastore.add_watch(url=url_for('test_endpoint', delay=delay, _external=True))
    client.get(url_for("ui.form_watch_checknow"), follow_redirects=True)

    deadline = time.time() + 10
    while uuid not in worker_pool.get_running_uuids() and time.time() < deadline:
        time.sleep(0.05)
    assert uuid in worker_pool.get_running_uuids(), "The check never started"
    return uuid


def test_a_check_still_running_is_waited_for(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    uuid = _start_slow_check(client, datastore, delay=2)

    assert wait_for_running_checks(timeout=10) is True

    # Nothing of it is left to be written later: it is done and its result is on the watch
    assert worker_pool.get_running_uuids() == []
    assert datastore.data['watching'][uuid].get('fetch_time'), "The check should have finished and saved its result"


def test_a_check_that_takes_too_long_is_reported(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    uuid = _start_slow_check(client, datastore, delay=3)

    started = time.time()
    assert wait_for_running_checks(timeout=0.5) is False
    assert time.time() - started < 2, "The wait should give up at its timeout"
    assert uuid in worker_pool.get_running_uuids()


def test_nothing_to_wait_for_returns_at_once(client, live_server, measure_memory_usage, datastore_path):
    # A check that the test before this one left behind may still be going
    assert wait_for_running_checks(timeout=10) is True

    started = time.time()
    assert wait_for_running_checks() is True
    assert time.time() - started < 0.2

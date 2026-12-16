#!/usr/bin/env python3
"""A check that never finishes fetching is stopped, so that it doesn't keep a worker from all the other watches"""
import asyncio
import time

import pytest
from flask import url_for

from changedetectionio import worker
from changedetectionio.processors.base import difference_detection_processor
from changedetectionio.processors.exceptions import ProcessorException
from changedetectionio.processors.text_json_diff.processor import perform_site_check
from changedetectionio.tests.util import delete_all_watches, wait_for_all_checks


def test_result_and_errors_are_passed_on():
    async def ok():
        return 'done'

    async def fails():
        raise TimeoutError("of the fetcher itself")

    for seconds in (0, 5):
        assert asyncio.run(worker._with_max_runtime(ok(), seconds, url='x')) == 'done'
        with pytest.raises(TimeoutError, match="of the fetcher itself"):
            asyncio.run(worker._with_max_runtime(fails(), seconds, url='x'))


def test_stopped_and_cleaned_up():
    cleaned_up = []

    async def never_ends():
        try:
            await asyncio.sleep(60)
        finally:
            cleaned_up.append(True)

    with pytest.raises(ProcessorException) as e:
        asyncio.run(worker._with_max_runtime(never_ends(), 0.1, url='x'))
    assert 'took longer than 0.1 seconds' in e.value.message
    assert cleaned_up == [True]


def test_something_that_ignores_being_cancelled(monkeypatch):
    monkeypatch.setattr(worker, 'PROCESSOR_CANCEL_GRACE_SECONDS', 0.1)
    release = []

    async def stubborn():
        while not release:
            try:
                await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                pass

    async def check():
        started = time.monotonic()
        with pytest.raises(ProcessorException):
            await worker._with_max_runtime(stubborn(), 0.1, url='x')
        took = time.monotonic() - started
        release.append(True)
        return took

    assert asyncio.run(check()) < 2


def test_stopping_the_worker_stops_the_check():
    stopped = []

    async def never_ends():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            stopped.append(True)
            raise

    async def check():
        waiting = asyncio.ensure_future(worker._with_max_runtime(never_ends(), 30, url='x'))
        await asyncio.sleep(0.05)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        await asyncio.sleep(0.05)

    asyncio.run(check())
    assert stopped == [True]


def test_how_long(monkeypatch):
    class Processor(difference_detection_processor):
        def __init__(self):
            pass

    monkeypatch.delenv('PROCESSOR_MAX_RUNTIME_SECONDS', raising=False)
    monkeypatch.delenv('PUPPETEER_MAX_PROCESSING_TIMEOUT_SECONDS', raising=False)
    assert worker._max_runtime_seconds(Processor()) == 300
    # What update_handler_alter plugins return doesn't have to be a processor
    assert worker._max_runtime_seconds(object()) == 300

    # An installation that gave its browser longer already
    monkeypatch.setenv('PUPPETEER_MAX_PROCESSING_TIMEOUT_SECONDS', '600')
    assert worker._max_runtime_seconds(Processor()) == 630

    monkeypatch.setenv('PROCESSOR_MAX_RUNTIME_SECONDS', '60')
    assert worker._max_runtime_seconds(Processor()) == 60
    monkeypatch.setenv('PROCESSOR_MAX_RUNTIME_SECONDS', '0')
    assert worker._max_runtime_seconds(Processor()) == 0

    # The processor knows best
    monkeypatch.setattr(Processor, 'max_runtime_seconds', 900)
    assert worker._max_runtime_seconds(Processor()) == 900


def test_check_that_never_ends(client, live_server, monkeypatch):
    fetch = perform_site_check.call_browser

    async def never_ends(self, *args, **kwargs):
        await asyncio.sleep(120)

    monkeypatch.setattr(perform_site_check, 'call_browser', never_ends)
    monkeypatch.setattr(perform_site_check, 'max_runtime_seconds', 1)

    datastore = client.application.config['DATASTORE']
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    client.get(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)
    watch = datastore.data['watching'][uuid]
    assert watch['last_error'] == "The check took longer than 1 seconds and was stopped"
    assert not watch.history_n
    assert b'took longer than 1 seconds' in client.get(url_for("watchlist.index")).data

    # The worker is free again, and the next check that works clears the error
    monkeypatch.setattr(perform_site_check, 'call_browser', fetch)
    monkeypatch.setattr(perform_site_check, 'max_runtime_seconds', 60)
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)
    assert not watch['last_error']
    assert watch.history_n == 1
    delete_all_watches(client)

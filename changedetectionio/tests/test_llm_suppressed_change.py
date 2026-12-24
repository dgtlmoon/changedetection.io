#!/usr/bin/env python3
"""
A change that the AI (or its budget) suppressed saves no snapshot, so it must stay findable:
the watch keeps comparing against the last snapshot that was saved. #5088
"""

import os
from unittest.mock import patch

from flask import url_for

from changedetectionio.llm.evaluator import _get_month_key
from changedetectionio.tests.util import delete_all_watches, wait_for_all_checks, write_test_file_and_sync

HTML_A = "<html><body><p>Job one</p></body></html>"
HTML_B = "<html><body><p>Job one</p><p>Job two</p></body></html>"

COMPLETION = 'changedetectionio.llm.client.completion'
REJECT = ('{"important": false, "summary": "Nothing relevant"}', 10, 5, 5)
ACCEPT = ('{"important": true, "summary": "New job"}', 10, 5, 5)


def _set_page(datastore_path, html):
    write_test_file_and_sync(os.path.join(datastore_path, "endpoint-content.txt"), html)


def _recheck(client):
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)


def _setup_watch(client, datastore_path, **llm):
    """A watch with an AI intent and HTML_A saved as its only snapshot"""
    datastore = client.application.config.get('DATASTORE')
    datastore.data['settings']['application']['llm'] = {
        'enabled': True, 'model': 'gpt-4o-mini', 'api_key': 'sk-test', **llm
    }
    _set_page(datastore_path, HTML_A)
    uuid = datastore.add_watch(
        url=url_for('test_endpoint', _external=True),
        extras={'llm_intent': 'Notify me when new jobs are posted'}
    )
    _recheck(client)
    watch = datastore.data['watching'][uuid]
    assert watch.history_n == 1
    return datastore, uuid, watch


def _newest_snapshot(watch):
    return watch.get_history_snapshot(timestamp=watch.newest_history_key)


def test_rejected_change_is_found_after_switching_ai_off(client, live_server, measure_memory_usage, datastore_path):
    datastore, uuid, watch = _setup_watch(client, datastore_path)
    saved_md5 = watch.get('previous_md5')

    with patch(COMPLETION, return_value=REJECT) as completion:
        _set_page(datastore_path, HTML_B)
        _recheck(client)
        assert completion.call_count == 1
        assert watch.history_n == 1
        assert watch.get('previous_md5') == saved_md5

        # Still rejected, and the same change is not paid for twice
        _recheck(client)
        datastore.clear_all_last_checksums()
        _recheck(client)
        assert completion.call_count == 1
        assert watch.history_n == 1

        # Only the edit form, the page stays the same. An unticked checkbox is not submitted, so AI is now off
        res = client.post(
            url_for("ui.ui_edit.edit_page", uuid=uuid),
            data={
                "url": url_for('test_endpoint', _external=True),
                "fetch_backend": "html_requests",
                "time_between_check_use_default": "y",
                "llm_intent": "Notify me when new jobs are posted",
            },
            follow_redirects=True,
        )
        assert b"Updated watch." in res.data
        # Saving the form replaces the watch object
        watch = datastore.data['watching'][uuid]
        _recheck(client)
        assert completion.call_count == 1

    assert watch.history_n == 2
    assert 'Job two' in _newest_snapshot(watch)

    delete_all_watches(client)


def test_page_going_back_after_a_rejected_change_is_not_a_change(client, live_server, measure_memory_usage, datastore_path):
    datastore, uuid, watch = _setup_watch(client, datastore_path)

    with patch(COMPLETION, return_value=REJECT) as completion:
        _set_page(datastore_path, HTML_B)
        _recheck(client)
        assert completion.call_count == 1

    # It would accept anything, but there is nothing to ask about
    with patch(COMPLETION, return_value=ACCEPT) as completion:
        _set_page(datastore_path, HTML_A)
        _recheck(client)
        assert completion.call_count == 0

    assert watch.history_n == 1

    delete_all_watches(client)


def test_change_skipped_by_budget_is_evaluated_when_there_is_budget_again(client, live_server, measure_memory_usage, datastore_path):
    datastore, uuid, watch = _setup_watch(client, datastore_path, budget_action='skip_check', token_budget_month=100)
    llm = datastore.data['settings']['application']['llm']

    with patch(COMPLETION, return_value=ACCEPT) as completion:
        llm['tokens_month_key'] = _get_month_key()
        llm['tokens_this_month'] = 100
        _set_page(datastore_path, HTML_B)
        _recheck(client)
        assert completion.call_count == 0
        assert watch.history_n == 1

        # The page stays the same, only the budget is back
        llm['tokens_this_month'] = 0
        _recheck(client)
        assert completion.call_count >= 1

    assert watch.history_n == 2
    assert 'Job two' in _newest_snapshot(watch)

    delete_all_watches(client)

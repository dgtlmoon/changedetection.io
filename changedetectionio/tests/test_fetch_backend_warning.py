#!/usr/bin/env python3
"""An unknown watch fetch_backend must be visible at creation and at fallback time."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from flask import url_for
from loguru import logger

from changedetectionio.content_fetchers import resolve_content_fetcher
from .util import delete_all_watches, set_original_response, wait_for_all_checks


def test_unknown_watch_fetch_backend_warns_when_using_default(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    set_original_response(datastore_path=datastore_path)
    datastore.data['settings']['application']['fetch_backend'] = 'html_requests'
    messages = []
    sink = logger.add(lambda message: messages.append(str(message)), level='WARNING')
    try:
        uuid = datastore.add_watch(
            url=url_for('test_endpoint', _external=True),
            extras={'fetch_backend': 'html_plugin_that_was_uninstalled'},
        )
        watch = datastore.data['watching'][uuid]
        client.post(url_for('ui.form_watch_checknow', uuid=uuid), follow_redirects=True)
        wait_for_all_checks(client)
        fetcher_class, selected_backend, _ = resolve_content_fetcher(watch, datastore)
        assert selected_backend == 'html_requests'
        assert watch.history_n == 1
        assert not watch.get('last_error'), watch.get('last_error')
        assert any(
            'html_plugin_that_was_uninstalled' in line and 'no registered fetcher' in line
            for line in messages
        ), messages
    finally:
        logger.remove(sink)
        delete_all_watches(client)


def test_cli_reports_invalid_fetch_backend_without_adding_watch():
    repo = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env['PYTHONPATH'] = str(repo) + os.pathsep + env.get('PYTHONPATH', '')
    env['ALLOW_IANA_RESTRICTED_ADDRESSES'] = 'true'
    with tempfile.TemporaryDirectory(prefix='cdio-invalid-backend-') as datastore_dir:
        result = subprocess.run(
            [
                sys.executable, str(repo / 'changedetection.py'),
                '-d', datastore_dir,
                '-u', 'http://127.0.0.1:1/never',
                '-u0', '{"fetch_backend": "html_plugin_that_was_uninstalled"}',
                '-r', 'all', '-b',
            ],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert 'html_plugin_that_was_uninstalled' in output, output
    assert 'no registered fetcher' in output, output
    assert 'Added watch:' not in output, output

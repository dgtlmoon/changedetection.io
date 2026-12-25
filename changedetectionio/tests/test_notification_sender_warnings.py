#!/usr/bin/env python3
"""A notification is failed when the sender says it was not sent, not when it only logs a warning on the way (#4989).
Matrix logs a WARNING about encrypted-room devices without a key while the message is delivered."""

import logging

import apprise
import pytest

from changedetectionio.notification.handler import process_notification
from changedetectionio.notification_service import NotificationContextData


@apprise.decorators.notify(on="cdtestwarnsent")
def _sent_with_a_warning(body, title, notify_type, *args, **kwargs):
    logging.getLogger('apprise').warning("Matrix E2EE: 3 device(s) in !room:example.org had no one-time key available")
    return True


@apprise.decorators.notify(on="cdtestnotsent")
def _not_sent(body, title, notify_type, *args, **kwargs):
    return False


def _n_object(url):
    return NotificationContextData({
        'notification_urls': [url],
        'notification_title': 'Title',
        'notification_body': 'Body',
        'notification_format': 'text',
        'tokens_rendered': True,
    })


def test_warning_from_a_sender_that_sent_is_not_a_failure(client, live_server, measure_memory_usage, datastore_path):
    sent = process_notification(_n_object('cdtestwarnsent://room'), live_server.app.config['DATASTORE'])
    assert len(sent) == 1
    # Kept with the attempt, so the warning can still be read in its "Full log"
    assert 'had no one-time key available' in sent[0]['sender_log']


def test_sender_that_did_not_send_is_a_failure(client, live_server, measure_memory_usage, datastore_path):
    with pytest.raises(Exception, match="cdtestnotsent"):
        process_notification(_n_object('cdtestnotsent://room'), live_server.app.config['DATASTORE'])

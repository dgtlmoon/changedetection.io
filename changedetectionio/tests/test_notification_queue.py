#!/usr/bin/env python3
"""The notification queue (notification_mechanism/): a notification is a file until it is sent, a failed one is
tried again and then kept in the failed list, and NOTIFICATION_QUEUE_HANDLER=minimum is the plain behaviour with
empty lists. The lists are pages under /settings/notifications/queue and two API endpoints for monitoring."""

import json
import os
import queue
import time

import pytest
from flask import url_for

from changedetectionio import notification_mechanism
from changedetectionio.notification_mechanism.FileQueued import FILENAME_RE
from changedetectionio.notification_service import NotificationContextData


class _Queue:
    """What the handler needs of the in-memory notification queue"""
    def __init__(self):
        self.q = queue.Queue()

    def put(self, item, **kwargs):
        self.q.put(item)
        return True

    def get(self):
        return self.q.get_nowait()

    def empty(self):
        return self.q.empty()


def _n_object(watch_uuid, urls):
    return NotificationContextData({
        'notification_urls': urls,
        'notification_title': 'Title {{watch_url}}',
        'notification_body': 'Body {{current_snapshot}}',
        'notification_format': 'text',
        'uuid': watch_uuid,
        'watch_url': 'https://changed.example/',
        'current_snapshot': 'now',
        'prev_snapshot': 'before',
    })


@pytest.fixture
def handler(client, live_server, datastore_path, monkeypatch):
    datastore = live_server.app.config['DATASTORE']
    q = _Queue()
    h = notification_mechanism.create_handler(datastore, q, name='file')
    h.start()
    # The pages and the API ask the application for its handler
    monkeypatch.setattr(notification_mechanism, '_handler', h)
    return h


def _names(handler, which):
    return sorted(n for n in os.listdir(os.path.join(handler.base_path, which)))


def test_one_file_per_notification_url_then_sent(client, live_server, measure_memory_usage, datastore_path, handler):
    watch_uuid = live_server.app.config['DATASTORE'].add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True})
    handler.put(_n_object(watch_uuid, ['json://first.example/a?secret=1', 'discord://1234/token']))

    queued = _names(handler, 'queue')
    assert len(queued) == 2
    first, second = (FILENAME_RE.match(n) for n in queued)
    assert (first.group('index'), first.group('type')) == ('1', 'json')
    assert (second.group('index'), second.group('type')) == ('2', 'discord')
    assert first.group('watch') == watch_uuid and first.group('attempts') == '0'
    # Nothing of the URL but its service in a name
    assert 'first.example' not in queued[0] and 'secret' not in queued[0]

    listed = handler.list_queued()
    assert [e['type'] for e in listed] == ['json', 'discord']
    assert set(listed[0]) == {'id', 'age', 'queued_at', 'state_at', 'type', 'index', 'watch_uuid', 'attempts'}

    # The in-memory queue has the names only, the notification is read when it is sent
    item = handler.notification_q.get()
    assert item == {'spool_file': queued[0], 'uuid': watch_uuid}
    n_object = handler.load(item)
    assert isinstance(n_object, NotificationContextData)
    assert n_object['notification_urls'] == ['json://first.example/a?secret=1'], "Its own URL only"
    assert n_object['notification_body'] == 'Body {{current_snapshot}}' and n_object['current_snapshot'] == 'now'

    handler.sent(item)
    assert len(_names(handler, 'queue')) == 1
    sent = handler.list_sent()
    assert len(sent) == 1 and sent[0]['attempts'] == 1 and sent[0]['id'] == first.group('id')
    detail = handler.get_item(sent[0]['id'])
    assert detail['state'] == 'sent' and detail['attempts_log'][0]['ok'] is True
    assert 'secret' not in json.dumps(detail), "The notification URL is only ever shown masked"

    # Deleted while it waits: nothing to send
    item = handler.notification_q.get()
    os.remove(os.path.join(handler.base_path, 'queue', item['spool_file']))
    assert handler.load(item) is None


def test_failed_is_tried_again_then_kept_as_failed(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    monkeypatch.setenv('NOTIFICATION_RETRY_DELAYS', '0,3600')
    handler.put(_n_object(None, ['json://user:hunter2secret@down.example/']))
    item = handler.notification_q.get()

    # Attempt 1 fails: stays in the queue, due again straight away (a delay of 0)
    handler.failed(item, Exception('Connection refused'))
    assert handler.failed_count() == 0
    assert handler.list_queued()[0]['attempts'] == 1
    assert handler.notification_q.empty()
    handler.requeue_due()
    item = handler.notification_q.get()

    # Attempt 2 fails: waits an hour, nothing is due
    handler.failed(item, Exception('Connection refused again'))
    handler.requeue_due()
    assert handler.notification_q.empty()
    waiting = handler.list_queued()[0]
    assert waiting['attempts'] == 2 and waiting['state_at'] > time.time() + 3000

    # What waits is picked up again when the application starts, and is not sent before its time
    restarted = notification_mechanism.create_handler(handler.datastore, _Queue(), name='file')
    restarted.start()
    assert restarted.notification_q.empty() and len(restarted.list_queued()) == 1

    # Attempt 3 fails: that was the last one
    item = {'spool_file': _names(handler, 'queue')[0]}
    handler.failed(item, Exception('Still refused'))
    assert handler.list_queued() == []
    assert handler.failed_count() == 1
    failed = handler.list_failed()[0]
    assert failed['attempts'] == 3
    detail = handler.get_item(failed['id'])
    assert [a['error'] for a in detail['attempts_log']] == ['Connection refused', 'Connection refused again', 'Still refused']

    # The pages
    res = client.get(url_for('settings.notifications.queue_failed'))
    assert res.status_code == 200 and failed['id'].encode() in res.data
    assert b'id="notification-failed-count"' in res.data, "The menu's red count"
    res = client.get(url_for('settings.notifications.queue_item', item_id=failed['id']))
    assert b'Still refused' in res.data
    assert b'hunter2secret' not in res.data, "Where it goes is only shown masked"
    assert client.get(url_for('settings.notifications.queue')).status_code == 200
    assert client.get(url_for('settings.notifications.queue_sent')).status_code == 200
    # An ID is matched against the names that are there, never made into a path
    res = client.get(url_for('settings.notifications.queue_item', item_id='..%2F..%2Fwatch.json'), follow_redirects=True)
    assert b'is not there any more' in res.data
    assert handler.get_item('../fail/' + failed['id']) is None

    # The API, for monitoring
    api_key = live_server.app.config['DATASTORE'].data['settings']['application'].get('api_access_token')
    res = client.get(url_for('notificationfailedlist'), headers={'x-api-key': api_key})
    assert res.status_code == 200
    assert [(e['id'], e['attempts']) for e in res.json] == [(failed['id'], 3)]
    assert isinstance(res.json[0]['age'], int)
    assert 'down.example' not in res.get_data(as_text=True)
    assert client.get(url_for('notificationqueuelist'), headers={'x-api-key': api_key}).json == []
    assert client.get(url_for('notificationfailedlist')).status_code == 403

    # Send again: back in the queue from attempt 0, off the failed list
    res = client.post(url_for('settings.notifications.queue_item_retry', item_id=failed['id']), follow_redirects=True)
    assert b'Queued to be sent again' in res.data
    assert handler.failed_count() == 0 and handler.list_queued()[0]['attempts'] == 0
    assert handler.notification_q.get()['spool_file'] == _names(handler, 'queue')[0]

    # Delete
    handler.failed({'spool_file': _names(handler, 'queue')[0]}, Exception('x'))
    monkeypatch.setenv('NOTIFICATION_RETRY_DELAYS', '')
    handler.put(_n_object(None, ['json://down.example/']))
    handler.failed(handler.notification_q.get(), Exception('No more attempts'))
    assert handler.failed_count() == 1
    res = client.post(url_for('settings.notifications.queue_item_delete', item_id=handler.list_failed()[0]['id']), follow_redirects=True)
    assert b'Deleted.' in res.data
    assert handler.list_failed() == [] and handler.failed_count() == 0


def test_minimum_handler_is_the_plain_queue(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    monkeypatch.setenv('NOTIFICATION_QUEUE_HANDLER', 'minimum')
    datastore = live_server.app.config['DATASTORE']
    q = _Queue()
    handler = notification_mechanism.create_handler(datastore, q)
    handler.start()
    assert handler.name == 'minimum'
    monkeypatch.setattr(notification_mechanism, '_handler', handler)

    n_object = _n_object(None, ['json://first.example/', 'json://second.example/'])
    handler.put(n_object)
    item = q.get()
    assert item is n_object and handler.load(item) is n_object, "The notification itself, as it always was"
    handler.failed(item, Exception('down'))
    handler.sent(item)
    assert not os.path.isdir(os.path.join(datastore.datastore_path, 'notifications', 'queue')) or \
           not os.listdir(os.path.join(datastore.datastore_path, 'notifications', 'queue'))
    assert handler.list_queued() == [] and handler.list_failed() == [] and handler.list_sent() == []
    assert handler.failed_count() == 0

    res = client.get(url_for('settings.notifications.queue_failed'))
    assert res.status_code == 200
    assert b"keeps no lists" in res.data
    assert b'id="notification-failed-count"' not in res.data


def test_file_that_cannot_be_written_is_still_sent(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    from changedetectionio.notification_mechanism import FileQueued

    def no_space(path, data):
        raise OSError(28, 'No space left on device')
    monkeypatch.setattr(FileQueued, '_write_json', no_space)
    handler.put(_n_object(None, ['json://first.example/', 'json://second.example/']))
    first, second = handler.notification_q.get(), handler.notification_q.get()
    assert isinstance(first, NotificationContextData) and first['notification_urls'] == ['json://first.example/']
    assert second['notification_urls'] == ['json://second.example/']
    assert handler.load(first) is first
    assert handler.list_queued() == []

#!/usr/bin/env python3
"""The notification queue (notification_delivery/): a notification is a file until it is sent, a failed one is
tried again and then kept in the failed list, and NOTIFICATION_QUEUE_HANDLER=minimum is the plain behaviour with
empty lists. The lists are pages under /settings/notifications/queue and two API endpoints for monitoring."""

import json
import os
import queue
import threading
import time

import pytest
from flask import url_for

from changedetectionio import notification_delivery
from changedetectionio.notification_delivery.FileQueued import FILENAME_RE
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
def handler(client, live_server, datastore_path, monkeypatch, tmp_path):
    datastore = live_server.app.config['DATASTORE']
    q = _Queue()
    h = notification_delivery.create_handler(datastore, q, name='file')
    # A directory of its own: the datastore's is also written to by the application of the other tests
    h.base_path = str(tmp_path / 'notifications')
    h.start()
    # The pages and the API ask the application for its handler
    app_handler = notification_delivery.get_handler()
    monkeypatch.setattr(notification_delivery, '_handler', h)
    # The application's notification runner asks for it too, every second: while sending is paused it took what
    # "Send now" let out before the test could look at it (pop_released() was None), and sent it. The runner keeps
    # the application's own handler, the test is the only runner of this one.
    monkeypatch.setattr(notification_delivery, 'get_handler',
                        lambda: app_handler if threading.current_thread().name.startswith('NotificationRunner-') else h)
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
    assert set(listed[0]) == {'id', 'age', 'queued_at', 'state_at', 'type', 'index', 'watch_uuid', 'attempts', 'sending', 'state', 'when'}
    assert not listed[0]['sending']

    # The in-memory queue has the names only, the notification is read when it is sent
    item = handler.notification_q.get()
    assert item == {'spool_file': queued[0], 'uuid': watch_uuid}
    n_object = handler.load(item)
    assert isinstance(n_object, NotificationContextData)
    # Claimed while it is sent: only one runner can have it
    assert '.s' in item['spool_file'] and handler.list_queued()[0]['sending']
    assert handler.load({'spool_file': queued[0]}) is None, "Not a second time under the name it had"
    assert len(n_object['notification_urls']) == 1 and n_object['notification_urls'][0].startswith('json://first.example/a?secret=1'), "Its own URL only"
    # The finished text, its tokens were filled in when it was queued
    assert n_object['notification_title'] == 'Title https://changed.example/' and n_object['notification_body'] == 'Body now'
    assert n_object['tokens_rendered'] is True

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
    restarted = notification_mechanism_create(handler)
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

    # The red count on the menu, on any page, until the activity list is opened
    assert b'id="notification-failed-count"' in client.get(url_for('watchlist.index')).data

    # The activity page: one list of everything, the selected notification next to it
    res = client.get(url_for('settings.notifications.queue', id=failed['id']))
    assert res.status_code == 200 and failed['id'].encode() in res.data
    assert b'Still refused' in res.data
    assert b'hunter2secret' not in res.data, "Where it goes is only shown masked"
    # Its row in the list is what the links to it end in, so the browser brings it into view
    anchor = f"nq-item-{failed['id']}"
    assert f'id="{anchor}"'.encode() in res.data
    assert f"id={failed['id']}#{anchor}".encode() in res.data
    assert b'id="notification-failed-count"' not in res.data, "Seen now"
    assert handler.failed_count() == 0 and len(handler.list_failed()) == 1, "Still in the list"
    assert b'id="notification-failed-count"' not in client.get(url_for('watchlist.index')).data
    # The addresses the lists had
    assert client.get(url_for('settings.notifications.queue_failed')).status_code == 302
    assert client.get(url_for('settings.notifications.queue_item', item_id=failed['id']), follow_redirects=True).status_code == 200
    assert client.get(url_for('settings.notifications.queue_item', item_id=failed['id'])).headers['Location'].endswith(f"#{anchor}")
    assert b'id="nq-watch-all"' not in res.data, "It has no watch"
    # The "Failed" tab: the same list with only what failed, how many, and how a notification gets there
    res = client.get(url_for('settings.notifications.queue', state='failed'))
    assert failed['id'].encode() in res.data
    assert b'<li class="tab active"><a href="/settings/notifications/queue?state=failed" id="nq-failed-tab">Failed (1)</a>' in res.data
    assert b'tried again <strong>2</strong> times (after 0 seconds, 1 hour)' in res.data
    assert b'kept for <strong>31</strong> days' in res.data
    assert b'id="nq-failed-tab">Failed (1)</a>' in client.get(url_for('settings.notifications.apprise')).data
    res = client.get(url_for('settings.notifications.queue'))
    assert b'id="nq-failed-info"' not in res.data and b'<li class="tab"><a href="/settings/notifications/queue?state=failed"' in res.data
    # Filtered to nothing
    res = client.get(url_for('settings.notifications.queue', state='sent'))
    assert b'id="notification-queue-empty"' in res.data and failed['id'].encode() not in res.data
    assert failed['id'].encode() in client.get(url_for('settings.notifications.queue', state=['sent', 'failed'], type='json')).data
    assert failed['id'].encode() not in client.get(url_for('settings.notifications.queue', type='discord')).data
    # An ID is matched against the names that are there, never made into a path
    res = client.get(url_for('settings.notifications.queue_item', item_id='not-the-id-of-a-notification'), follow_redirects=True)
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
    res = client.post(url_for('settings.notifications.queue_item_replay', item_id=failed['id']), follow_redirects=True)
    assert b'Queued to be sent again' in res.data
    assert handler.list_failed() == [] and handler.list_queued()[0]['attempts'] == 0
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
    res = client.get(url_for('settings.notifications.queue', state='failed'))
    assert b'id="nq-failed-tab">Failed (0)</a>' in res.data and b'Nothing in the failed queue.' in res.data
    assert b'is not tried again' in res.data, "No delays set: said so"


def test_error_on_the_watch_is_cleared_when_delivered(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    """The watch said "Notification error detected" until its next check, also when another attempt had delivered it"""
    monkeypatch.setenv('NOTIFICATION_RETRY_DELAYS', '0')
    datastore = live_server.app.config['DATASTORE']
    watch_uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True})
    watch = datastore.data['watching'][watch_uuid]

    def attempt(error=None):
        item = handler.notification_q.get()
        assert handler.load(item)
        notification_delivery.record_result(handler, datastore, item, watch_uuid, error=error)

    def shown():
        return b'Notification error detected' in client.get(url_for('watchlist.index')).data

    # Two URLs: the first one fails, that the second one is sent doesn't change that
    handler.put(_n_object(watch_uuid, ['json://down.example/', 'json://up.example/']))
    attempt(error=Exception('Connection refused'))
    assert shown()
    attempt()
    assert shown(), "The first one is still not delivered"
    # Its second attempt delivers it
    handler.requeue_due()
    attempt()
    assert not watch.get('last_notification_error')
    assert not shown()

    # Given up on: stays, whatever else is sent, until it is sent again from the failed list
    handler.put(_n_object(watch_uuid, ['json://down.example/']))
    attempt(error=notification_delivery.NotificationHardFail('Not allowed'))
    handler.put(_n_object(watch_uuid, ['json://up.example/']))
    attempt()
    assert shown()
    assert handler.retry(handler.list_failed()[0]['id'])
    attempt()
    assert not shown()

    # One that was given up on before the last check is not what a new error is about
    handler.put(_n_object(watch_uuid, ['json://down.example/']))
    attempt(error=notification_delivery.NotificationHardFail('Not allowed'))
    datastore.update_watch(uuid=watch_uuid, update_obj={'last_checked': int(time.time()) + 10, 'last_notification_error': False})
    handler.put(_n_object(watch_uuid, ['json://flaky.example/']))
    attempt(error=Exception('Connection refused'))
    assert shown()
    handler.requeue_due()
    attempt()
    assert not shown()

    # The plain queue keeps no lists, it can't know whether something else failed
    plain = notification_delivery.create_handler(datastore, _Queue(), name='minimum')
    notification_delivery.record_result(plain, datastore, {}, watch_uuid, error=Exception('Connection refused'))
    notification_delivery.record_result(plain, datastore, {}, watch_uuid)
    assert shown()
    # No watch (a test from the settings), or one that is gone
    notification_delivery.record_result(plain, datastore, {}, None, error=Exception('Connection refused'))
    notification_delivery.record_result(plain, datastore, {}, 'gone', error=Exception('Connection refused'))


def test_minimum_handler_is_the_plain_queue(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    monkeypatch.setenv('NOTIFICATION_QUEUE_HANDLER', 'minimum')
    datastore = live_server.app.config['DATASTORE']
    q = _Queue()
    handler = notification_delivery.create_handler(datastore, q)
    handler.start()
    assert handler.name == 'minimum'
    monkeypatch.setattr(notification_delivery, '_handler', handler)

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

    res = client.get(url_for('settings.notifications.queue'))
    assert res.status_code == 200
    assert b"keeps no lists" in res.data
    assert b'id="notification-failed-count"' not in res.data


def test_file_that_cannot_be_written_is_still_sent(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    from changedetectionio.notification_delivery import FileQueued

    def no_space(path, data):
        raise OSError(28, 'No space left on device')
    monkeypatch.setattr(FileQueued, '_write_json_new', no_space)
    handler.put(_n_object(None, ['json://first.example/', 'json://second.example/']))
    first, second = handler.notification_q.get(), handler.notification_q.get()
    assert isinstance(first, NotificationContextData) and first['notification_urls'][0].startswith('json://first.example/')
    assert second['notification_urls'][0].startswith('json://second.example/')
    # As finished as the file would have been
    assert first['tokens_rendered'] and first['notification_body'] == 'Body now'
    assert handler.load(first) is first
    assert handler.list_queued() == []


def test_screenshot_is_copied_with_the_notification(client, live_server, measure_memory_usage, datastore_path, handler):
    """A watch's screenshot file is overwritten by its next check, so the notification keeps its own copy, named
    after itself, and attaches it under the name the watch's file has."""
    source = os.path.join(datastore_path, 'last-screenshot.png')
    with open(source, 'wb') as f:
        f.write(b'first screenshot')
    n_object = _n_object(None, ['json://first.example/', 'json://second.example/'])
    n_object['screenshot'] = source
    handler.put(n_object)

    files = _names(handler, 'queue')
    screenshots = [n for n in files if n.endswith('-screenshot.png')]
    notifications = [n for n in files if n.endswith('.json')]
    assert len(screenshots) == 2 and len(notifications) == 2, "One copy for each notification URL"
    for name in notifications:
        parsed = FILENAME_RE.match(name)
        assert f"{parsed.group('ns')}-{parsed.group('index')}-{parsed.group('type')}-{parsed.group('watch')}-screenshot.png" in screenshots

    # The watch is checked again before the notification goes out
    with open(source, 'wb') as f:
        f.write(b'a later screenshot')
    item = handler.notification_q.get()
    loaded = handler.load(item)
    assert loaded['screenshot'].startswith('file://') and loaded['screenshot'].endswith('?name=last-screenshot.png')
    import apprise
    attachment = apprise.AppriseAttachment()
    assert attachment.add(loaded['screenshot'])
    assert attachment[0].name == 'last-screenshot.png'
    with open(attachment[0].path, 'rb') as f:
        assert f.read() == b'first screenshot'

    # It goes where the notification goes, and is deleted with it
    handler.sent(item)
    assert len([n for n in _names(handler, 'sent') if n.endswith('-screenshot.png')]) == 1
    monkeypatch_delays = os.environ.get('NOTIFICATION_RETRY_DELAYS')
    os.environ['NOTIFICATION_RETRY_DELAYS'] = ''
    try:
        handler.failed(handler.notification_q.get(), Exception('down'))
    finally:
        if monkeypatch_delays is None:
            os.environ.pop('NOTIFICATION_RETRY_DELAYS', None)
        else:
            os.environ['NOTIFICATION_RETRY_DELAYS'] = monkeypatch_delays
    assert _names(handler, 'queue') == []
    assert len(_names(handler, 'fail')) == 2
    assert handler.delete(handler.list_failed()[0]['id'])
    assert _names(handler, 'fail') == []


def test_no_two_notifications_ever_get_the_same_file(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    import threading
    from changedetectionio.notification_delivery import FileQueued

    # A clock that stands still, and "random" that is not: the names still differ
    monkeypatch.setattr(FileQueued.time, 'time_ns', lambda: 1795952000000000000)
    monkeypatch.setattr(FileQueued.secrets, 'token_hex', lambda n: 'abcdef12')
    threads = [threading.Thread(target=lambda: handler.put(_n_object(None, ['json://first.example/']))) for _ in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(_names(handler, 'queue')) == 40
    assert len({e['id'] for e in handler.list_queued()}) == 40

    # A name that is taken is never written over
    taken = os.path.join(handler.base_path, 'queue', _names(handler, 'queue')[0])
    with pytest.raises(FileExistsError):
        FileQueued._write_json_new(taken, {'other': 'notification'})
    with open(taken) as f:
        assert 'other' not in json.load(f)
    assert not [n for n in os.listdir(os.path.join(handler.base_path, 'queue')) if n.endswith('.tmp')]


def test_interrupted_send_and_hard_fail(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    from changedetectionio.notification_delivery import NotificationHardFail
    monkeypatch.setenv('NOTIFICATION_RETRY_DELAYS', '3600')

    # Being sent when the application stopped: a failed attempt, due again when it starts
    handler.put(_n_object(None, ['json://first.example/']))
    assert handler.load(handler.notification_q.get())
    restarted = notification_mechanism_create(handler)
    again = restarted.notification_q.get()
    assert FILENAME_RE.match(again['spool_file']).group('attempts') == '1'
    detail = restarted.get_item(restarted.list_queued()[0]['id'])
    assert detail['attempts_log'][0]['error'] == 'The application stopped while this was being sent'

    # And when that was its last attempt it is a failed one, not sent over and over
    assert restarted.load(again)
    once_more = notification_mechanism_create(handler)
    assert once_more.notification_q.empty() and once_more.list_queued() == []
    assert once_more.failed_count() == 1

    # Something waiting cannot fix: straight to failed, whatever attempts are left
    handler.put(_n_object(None, ['json://blocked.example/']))
    item = handler.notification_q.get()
    handler.load(item)
    handler.failed(item, NotificationHardFail('Not allowed', user_message='That address is not allowed'))
    assert handler.list_queued() == []
    assert len(handler.list_failed()) == 2

    # What it needs is usually changed with a restart: it is tried once more when the application starts. The
    # one that ran out of attempts stays failed.
    blocked_id = FILENAME_RE.match(item['spool_file']).group('id')
    refused = NotificationHardFail('Not allowed', user_message='That address is not allowed')

    def start_again():
        """The application starts: (the handler, what it put on the queue for another try or None)"""
        started = notification_mechanism_create(handler)
        return started, (None if started.notification_q.empty() else started.notification_q.get())

    started, again = start_again()
    assert FILENAME_RE.match(again['spool_file']).group('id') == blocked_id
    assert FILENAME_RE.match(again['spool_file']).group('attempts') == '1', "Its attempts are kept"
    assert started.notification_q.empty(), "Only the hard failed one"
    assert [i['id'] for i in started.list_queued()] == [blocked_id] and len(started.list_failed()) == 1
    assert started.failed_count() == 1

    # Still refused: failed again, and tried at 3 starts in all (NOTIFICATION_HARD_FAIL_START_RETRIES)
    for start in (1, 2, 3):
        started.load(again)
        started.failed(again, refused)
        assert len(started.list_failed()) == 2 and started.list_queued() == []
        assert len(started.get_item(blocked_id)['attempts_log']) == start + 1
        started, again = start_again()
        assert (again is not None) == (start < 3), f"Start {start + 1}"
    # Given up on: a failed one like the other, there for a Replay by hand
    assert len(started.list_failed()) == 2 and started.list_queued() == []
    assert start_again()[1] is None
    assert started.replay(blocked_id)
    again = started.notification_q.get()
    started.load(again)
    started.sent(again)
    assert len(started.list_failed()) == 1 and [i['id'] for i in started.list_sent()] == [blocked_id]

    # One that goes out at its first start after is simply sent, and NOTIFICATION_HARD_FAIL_START_RETRIES=0 is never
    handler.put(_n_object(None, ['json://blocked.example/']))
    item = handler.notification_q.get()
    handler.load(item)
    handler.failed(item, refused)
    monkeypatch.setenv('NOTIFICATION_HARD_FAIL_START_RETRIES', '0')
    assert start_again()[1] is None
    monkeypatch.delenv('NOTIFICATION_HARD_FAIL_START_RETRIES')
    assert start_again()[1] is None, "Given up on at that start, for good"

    # One line per attempt, with the time and its UTC offset, and of the URL only the service and the host
    with open(os.path.join(handler.base_path, 'notifications.log')) as f:
        log = f.read()
    assert ' FAILED ' in log and 'attempt=1' in log and 'Not allowed' in log
    assert ' to=json://blocked.example/**** ' in log
    import re
    assert all(re.match(r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[+-]\d{4} (SENT|FAILED) ', line) for line in log.splitlines())


def test_failed_is_kept_for_31_days(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    monkeypatch.setenv('NOTIFICATION_RETRY_DELAYS', '')
    fail_dir = os.path.join(handler.base_path, 'fail')
    for days_ago in (20, 32):
        handler.put(_n_object(None, ['json://down.example/']))
        item = handler.notification_q.get()
        handler.load(item)
        handler.failed(item, Exception('Connection refused'))
        # Failed that long ago, which is only what its name says
        name = [n for n in os.listdir(fail_dir) if n.startswith(FILENAME_RE.match(item['spool_file']).group('id'))][0]
        parsed = FILENAME_RE.match(name)
        os.rename(os.path.join(fail_dir, name),
                  os.path.join(fail_dir, f"{parsed.group('id')}.a1.t{int(time.time()) - days_ago * 86400}.json"))

    # Looked at when the application starts
    assert len(notification_mechanism_create(handler).list_failed()) == 1, "The one of 32 days ago is gone"
    monkeypatch.setenv('NOTIFICATION_FAILED_KEEP_DAYS', '15')
    assert notification_mechanism_create(handler).list_failed() == []


def test_notification_log_has_only_the_host_of_the_url_and_is_rotated(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    log_path = os.path.join(handler.base_path, 'notifications.log')

    def send_one():
        handler.put(_n_object(None, ['json://someuser:s3cretPassw0rd@first.example/hook/t0ken-in-the-path?key=another-s3cret']))
        item = handler.notification_q.get()
        handler.load(item)
        handler.sent(item)

    def logs():
        return sorted(name for name in os.listdir(handler.base_path) if name.startswith('notifications.log'))

    send_one()
    with open(log_path) as f:
        line = f.read().strip()
    assert ' SENT ' in line and line.endswith(' to=json://first.example/****')
    for secret in ('someuser', 's3cretPassw0rd', 't0ken-in-the-path', 'another-s3cret'):
        assert secret not in line

    # Over the size: it becomes .1 and a new one is started, the ones before move up, the oldest is dropped
    from changedetectionio.notification_delivery import FileQueued
    monkeypatch.setattr(FileQueued, 'LOG_FILES_KEPT', 2)
    monkeypatch.setenv('ROTATE_NOTIFICATION_LOG_MB', '1')
    for marker in ('first', 'second', 'third'):
        with open(log_path, 'w') as f:
            f.write(marker + '\n' + 'x' * (1024 * 1024))
        send_one()
    assert logs() == ['notifications.log', 'notifications.log.1', 'notifications.log.2']
    with open(log_path + '.1') as f:
        assert f.readline().strip() == 'third'
    with open(log_path + '.2') as f:
        assert f.readline().strip() == 'second'
    with open(log_path) as f:
        assert f.read().count('\n') == 1

    # 0: never rotated
    monkeypatch.setenv('ROTATE_NOTIFICATION_LOG_MB', '0')
    with open(log_path, 'w') as f:
        f.write('x' * (2 * 1024 * 1024) + '\n')
    send_one()
    assert logs() == ['notifications.log', 'notifications.log.1', 'notifications.log.2']
    assert os.path.getsize(log_path) > 2 * 1024 * 1024


def notification_mechanism_create(handler):
    restarted = notification_delivery.create_handler(handler.datastore, _Queue(), name='file')
    restarted.base_path = handler.base_path
    restarted.start()
    return restarted


def test_query_pages_filters_and_replay(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    """The list is one query of the handler: states, service, watch, offset and limit. The page's pager and its
    "Items per page" are that and nothing else."""
    from changedetectionio.notification_delivery import NotificationQuery
    monkeypatch.setenv('NOTIFICATION_RETRY_DELAYS', '')
    watch_uuid = live_server.app.config['DATASTORE'].add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True})
    for i in range(6):
        handler.put(_n_object(watch_uuid if i % 2 else None, ['json://first.example/', 'discord://1234/token']))
    items = [handler.notification_q.get() for _ in range(12)]
    for item in items[:4]:
        handler.load(item)
        handler.sent(item)
    for item in items[4:7]:
        handler.failed(item, Exception('down'))

    everything = handler.query(NotificationQuery(limit=None))
    assert everything.total == 12 and len(everything.items) == 12
    assert everything.state_counts == {'queued': 5, 'failed': 3, 'sent': 4}
    assert everything.types == ['discord', 'json']
    assert [i['when'] for i in everything.items] == sorted((i['when'] for i in everything.items), reverse=True), "Newest first"

    page = handler.query(NotificationQuery(states=('failed', 'sent'), offset=5, limit=5))
    assert page.total == 7 and len(page.items) == 2, "The last page of 7 by fives"
    assert {i['state'] for i in handler.query(NotificationQuery(states=('sent',))).items} == {'sent'}
    assert handler.query(NotificationQuery(type='discord', limit=None)).total == 6
    assert handler.query(NotificationQuery(watch_uuid=watch_uuid, limit=None)).total == 6

    # The tab says how many are waiting, on this page and on the notification settings
    for endpoint in ('settings.notifications.queue', 'settings.notifications.apprise'):
        tab = client.get(url_for(endpoint)).get_data(as_text=True).split('id="nq-activity-tab">')[1].split('</a>')[0]
        assert 'Activity (5)' in tab

    # From a selected one to everything of its watch: the list with only the watch's UUID as its filter
    of_watch = handler.query(NotificationQuery(watch_uuid=watch_uuid, states=('failed',))).items[0]
    res = client.get(url_for('settings.notifications.queue', state='failed', id=of_watch['id']))
    assert f'id="nq-watch-all" href="/settings/notifications/queue?watch={watch_uuid}">All notifications for watch UUID {watch_uuid}</a>'.encode() in res.data
    assert client.get(url_for('settings.notifications.queue', watch=watch_uuid)).data.count(b'<li class="nq-row') == 6

    # The page: its own "Items per page", remembered, and the pager
    res = client.get(url_for('settings.notifications.queue', per_page=25))
    assert res.data.count(b'<li class="nq-row') == 12
    assert 'notifications_per_page=25' in res.headers.get('Set-Cookie', '')
    assert b'<option value="25" selected>' in res.data
    assert b'rel="next"' not in res.data
    # A row's menu
    assert b'View logs' in res.data and b'Copy ID' in res.data and b'Replay' in res.data

    # Replay: one that was sent goes out once more as a new notification, the sent one stays
    sent_id = handler.list_sent()[0]['id']
    res = client.post(url_for('settings.notifications.queue_item_replay', item_id=sent_id), follow_redirects=True)
    assert b'Queued to be sent again' in res.data
    assert len(handler.list_sent()) == 4 and len(handler.list_queued()) == 6
    replayed = handler.notification_q.get()
    assert sent_id not in replayed['spool_file']
    assert len(handler.load(replayed)['notification_urls']) == 1


def test_pause_all_sending_edit_and_send_now(client, live_server, measure_memory_usage, datastore_path, handler):
    """Paused (an application setting): nothing is sent, notifications wait, and from its menu a waiting one can
    be edited or sent now on its own."""
    datastore = live_server.app.config['DATASTORE']
    handler.put(_n_object(None, ['json://first.example/']))
    handler.put(_n_object(None, ['json://second.example/']))
    first_id, second_id = (e['id'] for e in handler.list_queued())

    assert not handler.is_paused()
    page = client.get(url_for('settings.notifications.queue')).data
    assert b'id="nq-pause"' in page and b'nq-send-now' not in page
    # A waiting one can be edited whether sending is paused or not
    assert b'nq-edit-link' in page

    res = client.post(url_for('settings.notifications.queue_pause'), data={'paused': 'on'}, follow_redirects=True)
    assert handler.is_paused() and datastore.data['settings']['application']['notifications_paused'] is True
    assert b'Sending is paused' in res.data and b'nq-send-now' in res.data
    # A setting, so the next start is paused too
    assert notification_mechanism_create(handler).is_paused()
    assert handler.pop_released() is None

    # The form, with what is being edited above it
    res = client.get(url_for('settings.notifications.queue', id=first_id, edit=1))
    assert b'id="nq-edit"' in res.data and b'Body now' in res.data and b'{{' not in res.data.split(b'id="nq-edit"')[1].split(b'</dialog>')[0]
    assert handler.get_item(first_id)['path'].encode() in res.data

    res = client.post(url_for('settings.notifications.queue_item_edit', item_id=first_id),
                      data={'notification_title': 'Edited title', 'notification_body': 'Edited body {{watch_url}}\nsecond line'},
                      follow_redirects=True)
    assert b'Notification changed' in res.data
    detail = handler.get_item(first_id)
    assert detail['title'] == 'Edited title' and detail['body'] == 'Edited body {{watch_url}}\nsecond line' and detail['edited']
    assert detail['state'] == 'queued' and not detail['sending'], "Waiting again, under the name it had"

    # "Send now": that one goes to the runner, the other stays
    res = client.post(url_for('settings.notifications.queue_item_send_now', item_id=first_id), follow_redirects=True)
    assert b'Sending that one now' in res.data
    released = handler.pop_released()
    assert first_id in released['spool_file'] and handler.pop_released() is None
    n_object = handler.load(released)
    assert n_object['notification_body'] == 'Edited body {{watch_url}}\nsecond line' and 'edits_log' not in n_object
    handler.sent(released)
    assert [e['id'] for e in handler.list_queued()] == [second_id]

    # One that is being sent is not edited or sent twice
    second = {'spool_file': [n for n in os.listdir(os.path.join(handler.base_path, 'queue')) if second_id in n][0]}
    assert handler.load(second)
    assert not handler.update_item(second_id, body='It is on its way') and not handler.send_now(second_id)

    client.post(url_for('settings.notifications.queue_pause'), data={'paused': 'off'}, follow_redirects=True)
    assert not handler.is_paused() and not datastore.data['settings']['application']['notifications_paused']


def test_waiting_notification_edited_while_sending_is_on_is_not_lost(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    """Not paused: one that waits for another attempt can be edited, and is still sent afterwards."""
    monkeypatch.setenv('NOTIFICATION_RETRY_DELAYS', '0,3600')
    handler.put(_n_object(None, ['json://down.example/']))
    handler.failed(handler.notification_q.get(), Exception('down'))
    item_id = handler.list_queued()[0]['id']
    assert handler.update_item(item_id, body='Fixed')
    # Due (a delay of 0): back in line once, as the file it was
    handler.requeue_due()
    names = []
    while not handler.notification_q.empty():
        names.append(handler.notification_q.get())
    loaded = [n for n in (handler.load(name) for name in names) if n is not None]
    assert len(loaded) == 1 and loaded[0]['notification_body'] == 'Fixed'


def test_failed_notification_shows_what_was_sent_and_can_be_fixed(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    """The other end did not like it (broken JSON in the body, say): the failed notification shows the body as it
    was really sent, with every token filled in, and can be edited and sent again - no pausing needed."""
    monkeypatch.setenv('NOTIFICATION_RETRY_DELAYS', '')
    watch_uuid = live_server.app.config['DATASTORE'].add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True})
    n_object = _n_object(watch_uuid, ['json://hooks.example/'])
    n_object['notification_body'] = '{"text": "{{watch_url}} changed", }'
    handler.put(n_object)
    handler.failed(handler.notification_q.get(), Exception('400 Bad Request: Unexpected token } in JSON at position 41'))
    failed = handler.list_failed()[0]

    res = client.get(url_for('settings.notifications.queue', id=failed['id']))
    page = res.get_data(as_text=True)
    # The body as it is sent, not only its template
    assert 'id="nq-rendered-body"' in page
    # A long body is cut off by the page's script until "Show all" (tests/UI/puppeteer/test_notification_long_body.py):
    # the button for that is there, hidden, so without the script the body is simply whole
    assert 'data-nq-collapsible' in page
    assert 'data-nq-show-all="nq-rendered-body"' in page and 'aria-expanded="false" hidden' in page
    assert '{&#34;text&#34;: &#34;https://changed.example/ changed&#34;, }' in page
    assert 'Unexpected token' in page
    assert 'id="notification-edit"' in page and not handler.is_paused()
    # The status the other end answered with, as a pill at the start of the attempt
    assert 'nq-attempt-pill' in page and '</i>400</span>' in page

    # The form says what the last attempt said, and has the finished text: no tokens, so no list of them
    page = client.get(url_for('settings.notifications.queue', id=failed['id'], edit=1)).get_data(as_text=True)
    form = page.split('id="nq-edit"')[1].split('</dialog>')[0]
    assert 'nq-edit-last-error' in form and 'id="nq-edit-save-send"' in form
    assert 'https://changed.example/ changed' in form and '{{' not in form
    assert 'Show token/placeholders' not in form

    # Fixed and sent again in one go. What is typed is what is sent, "{{" in it is not a token
    fixed = '{"text": "https://changed.example/ changed", "note": "{{not a token}}"}'
    res = client.post(url_for('settings.notifications.queue_item_edit', item_id=failed['id']),
                      data={'notification_title': 'Title', 'notification_body': fixed, 'send': '1'}, follow_redirects=True)
    assert b'changed and queued to be sent again' in res.data
    assert handler.list_failed() == []
    again = handler.load(handler.notification_q.get())
    assert again['notification_body'] == fixed and again['tokens_rendered']
    from changedetectionio.notification.handler import process_notification
    again['notification_urls'] = ['null://']
    assert process_notification(again, live_server.app.config['DATASTORE'])[0]['body'] == fixed

    # One that was delivered is not edited
    handler.put(_n_object(None, ['json://first.example/']))
    item = handler.notification_q.get()
    handler.load(item)
    handler.sent(item)
    assert not handler.update_item(handler.list_sent()[0]['id'], body='x')


def test_tokens_are_filled_in_when_it_is_queued(client, live_server, measure_memory_usage, datastore_path, handler):
    """By the time a notification is in the queue nothing in it is a token any more: title, body and URL are the
    finished text. What happens to the watch or the settings afterwards does not change it, and it is never
    rendered a second time."""
    from changedetectionio.notification.handler import process_notification
    datastore = live_server.app.config['DATASTORE']
    watch_uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True, 'title': 'Before'})
    n_object = NotificationContextData({
        'notification_urls': ['json://hooks.example/?watch={{watch_uuid}}', 'null://'],
        'notification_title': '{{watch_title}} changed',
        'notification_body': 'Now: {{current_snapshot}} / was: {{prev_snapshot}} / {{watch_url}} / {{diff_url}}',
        'notification_format': 'text',
        'uuid': watch_uuid,
        'watch_url': 'https://changed.example/',
        # What the page itself says looks like a token, and stays what the page says
        'current_snapshot': 'price {{ 7 * 6 }}',
        'prev_snapshot': 'price 41',
    })
    handler.put(n_object)

    files = sorted(n for n in os.listdir(os.path.join(handler.base_path, 'queue')) if n.endswith('.json'))
    assert len(files) == 2
    with open(os.path.join(handler.base_path, 'queue', files[0])) as f:
        stored = json.load(f)
    assert stored['tokens_rendered'] is True
    assert stored['notification_title'] == 'Before changed'
    assert stored['notification_body'].startswith('Now: price {{ 7 * 6 }} / was: price 41 / https://changed.example/ / ')
    assert f'/diff/{watch_uuid}' in stored['notification_body']
    assert len(stored['notification_urls']) == 1 and stored['notification_urls'][0].startswith(f'json://hooks.example/?watch={watch_uuid}')
    for field in ('watch_title', 'watch_url', 'watch_uuid', 'current_snapshot', 'prev_snapshot', 'diff_url'):
        assert '{{' + field not in json.dumps([stored['notification_title'], stored['notification_body'], stored['notification_urls']])

    # The watch is renamed, the system's templates are changed: what waits is what it was
    datastore.data['watching'][watch_uuid]['title'] = 'After'
    datastore.data['settings']['application']['notification_title'] = 'Something else {{watch_url}}'
    items = [handler.notification_q.get(), handler.notification_q.get()]
    loaded = handler.load(items[1])
    assert loaded['notification_title'] == 'Before changed'

    # Sent as it is: the page's "{{ 7 * 6 }}" is not worked out now either
    sent = process_notification(loaded, datastore)
    assert sent[0]['title'] == 'Before changed'
    assert sent[0]['body'].startswith('Now: price {{ 7 * 6 }} / was: price 41 / ')
    # (Only the part before the address with the watch's UUID in it, which can have any digits)
    assert sent[0]['body'].split(' / ')[0] == 'Now: price {{ 7 * 6 }}'
    # And the page shows that same text as what is sent
    page = client.get(url_for('settings.notifications.queue', id=handler.list_queued()[0]['id'])).get_data(as_text=True)
    assert 'Before changed' in page and 'price {{ 7 * 6 }}' in page


def test_template_that_cannot_be_made_fails_when_it_is_queued(client, live_server, measure_memory_usage, datastore_path, handler):
    """A broken template is found out when the notification is queued: straight to failed with the reason, where
    the template (still a template, this once) can be put right and sent again."""
    n_object = _n_object(None, ['json://first.example/'])
    n_object['notification_body'] = 'Unclosed {{ watch_url '
    handler.put(n_object)
    assert handler.notification_q.empty() and handler.list_queued() == []
    failed = handler.list_failed()[0]
    detail = handler.get_item(failed['id'])
    assert not detail['tokens_rendered']
    assert 'could not be made from its template' in detail['attempts_log'][0]['error']

    page = client.get(url_for('settings.notifications.queue', id=failed['id'], edit=1)).get_data(as_text=True)
    assert 'id="nq-rendered-error"' in page
    form = page.split('id="nq-edit"')[1].split('</dialog>')[0]
    # Its template, with the list of tokens of the notification settings under it
    assert 'Unclosed {{ watch_url' in form
    assert 'Show token/placeholders' in form and 'id="token-table"' in form

    res = client.post(url_for('settings.notifications.queue_item_edit', item_id=failed['id']),
                      data={'notification_title': 'Title', 'notification_body': 'Closed {{ watch_url }}', 'send': '1'}, follow_redirects=True)
    assert b'changed and queued to be sent again' in res.data
    again = handler.load(handler.notification_q.get())
    assert again['notification_body'] == 'Closed {{ watch_url }}' and not again.get('tokens_rendered'), "Rendered when it is sent, this once"


def test_nothing_of_a_notification_is_markup_on_the_page(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    """A watch's title, what a page said, what the other end answered: all of it is somebody else's text, shown
    as text."""
    monkeypatch.setenv('NOTIFICATION_RETRY_DELAYS', '')
    datastore = live_server.app.config['DATASTORE']
    attack = '<script>alert(1)</script><img src=x onerror=alert(2)>"\'>'
    watch_uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True, 'title': 'T ' + attack})
    n_object = _n_object(watch_uuid, ['json://first.example/'])
    n_object.update({'notification_title': 'Title ' + attack, 'notification_body': 'Body ' + attack + ' {{current_snapshot}}',
                     'current_snapshot': 'Page ' + attack})
    handler.put(n_object)
    handler.failed(handler.notification_q.get(), Exception('500 ' + attack))
    failed = handler.list_failed()[0]

    for args in ({'id': failed['id']}, {'id': failed['id'], 'edit': 1}, {}):
        page = client.get(url_for('settings.notifications.queue', **args)).get_data(as_text=True)
        assert '<script>alert(1)' not in page and '<img src=x' not in page
        assert 'onerror=alert(2)>' not in page.replace('&lt;img src=x onerror=alert(2)&gt;', '')
    assert '&lt;script&gt;alert(1)' in page

    # The watch's name links to it in the watch list, found by its UUID
    page = client.get(url_for('settings.notifications.queue', id=failed['id'])).get_data(as_text=True)
    link = page.split('id="nq-watch-link" href="')[1].split('"')[0]
    assert watch_uuid in link
    other = datastore.add_watch(url=url_for('test_endpoint', _external=True) + '?other', extras={'paused': True})
    listed = client.get(link.replace('&amp;', '&')).get_data(as_text=True)
    assert f'data-watch-uuid="{watch_uuid}"' in listed and f'data-watch-uuid="{other}"' not in listed
    # The start of a UUID finds it too, a few characters of it do not find everything
    assert f'data-watch-uuid="{watch_uuid}"' in client.get(url_for('watchlist.index', q=watch_uuid[:8])).get_data(as_text=True)
    assert f'data-watch-uuid="{watch_uuid}"' not in client.get(url_for('watchlist.index', q=watch_uuid[:3])).get_data(as_text=True)


def test_send_test_notification_goes_through_the_queue(client, live_server, measure_memory_usage, datastore_path):
    """The "Send test notification" button (watch, group and main settings) queues like any other notification,
    so it is in the activity list with what was sent, and still answers with how it went."""
    datastore = live_server.app.config['DATASTORE']
    watch_uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True})
    handler = notification_delivery.get_handler()
    assert handler.name == 'file'
    before = {e['id'] for e in handler.list_sent()}

    res = client.post(url_for('ui.ui_notification.ajax_callback_send_notification_test', watch_uuid=watch_uuid),
                      data={'notification_urls': url_for('test_notification_endpoint', _external=True).replace('http', 'json'),
                            'notification_title': 'Test of {{watch_url}}',
                            'notification_body': 'A test body', 'notification_format': 'text', 'window_url': 'https://test.example/'})
    assert res.status_code == 200 and b'OK - Sent test notifications' in res.data

    new = [e for e in handler.list_sent() if e['id'] not in before]
    assert len(new) == 1 and new[0]['watch_uuid'] == watch_uuid
    detail = handler.get_item(new[0]['id'])
    # (The watch's own address: its tokens are filled in from the watch the button was pressed for)
    assert detail['is_test'] and detail['title'] == 'Test of ' + url_for('test_endpoint', _external=True) and detail['attempts_log'][0]['ok']

    # One that cannot be delivered says so on the button, and is in the list to be looked at
    res = client.post(url_for('ui.ui_notification.ajax_callback_send_notification_test', watch_uuid=watch_uuid),
                      data={'notification_urls': 'json://127.0.0.1:1/nothing-listens-here', 'notification_title': 'T',
                            'notification_body': 'B', 'notification_format': 'text'})
    assert res.status_code == 400 and b'see Notifications > Activity' in res.data
    # The button answers when the failed attempt is written in the notification's file, its name gets the count of
    # attempts just after that, so give it a moment
    deadline = time.time() + 10
    while True:
        listed = handler.list_queued() + handler.list_failed()
        if any(e['type'] == 'json' and e['attempts'] >= 1 for e in listed) or time.time() > deadline:
            break
        time.sleep(0.1)
    assert any(e['type'] == 'json' and e['attempts'] >= 1 for e in listed), listed
    client.post(url_for("ui.form_delete", uuid="all"), follow_redirects=True)


@pytest.mark.parametrize('style, watch_setting', [('htmlcolor', 'System default'), ('htmlcolor', 'htmlcolor'), ('html', 'html'),
                                                    ('markdown', 'markdown'), ('text', 'text')])
def test_what_is_queued_is_marked_up_for_its_service(client, live_server, measure_memory_usage, datastore_path, handler, style, watch_setting):
    """What waits in the queue is finished for the service it goes to, in every notification style: the diff's
    colours are markup already, none of the diff's internal markers are left in it, and sending it changes
    nothing more. (With "HTML Color" - also as the system default of a watch left on "System default" - the
    queue showed @changed_PLACEMARKER_OPEN... where the coloured text belongs.)"""
    from changedetectionio.notification.handler import process_notification
    datastore = live_server.app.config['DATASTORE']
    datastore.data['settings']['application']['notification_format'] = style
    watch_uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True})
    n_object = NotificationContextData({
        'notification_urls': ['mailtos://user:pass@mail.example/?to=me@example.net', 'discord://1234567890/abcdefghij', 'json://hooks.example/'],
        'notification_title': 'Change on {{watch_url}}',
        'notification_body': '{{watch_url}} had a change.\n---\n{{diff}}\n---\n',
        'notification_format': watch_setting,
        'uuid': watch_uuid,
        'watch_url': 'https://changed.example/',
        'prev_snapshot': 'Example text: example test\nExample text: change detection is cool\nExample text: some more examples\n',
        'current_snapshot': 'Example text: example test\nExample text: change detection is fantastic\nExample text: even more examples\n',
    })
    handler.put(n_object)

    queued = handler.list_queued()
    assert [e['type'] for e in queued] == ['mailtos', 'discord', 'json']
    for entry in queued:
        detail = handler.get_item(entry['id'])
        assert detail['tokens_rendered'] and detail['style'] == style
        body = detail['body']
        # (Discord's sender is the one that is given the diff's markers: it makes its coloured blocks from them)
        if not (entry['type'] == 'discord' and style == 'htmlcolor'):
            assert 'PLACEMARKER' not in body, f"{entry['type']} in {style}: {body}"
        assert 'PLACEMARKER' not in detail['title']
        assert '{{' not in body
        assert 'change detection is fantastic' in body and 'https://changed.example/ had a change.' in body

        # The page shows that, and the style by its name
        page = client.get(url_for('settings.notifications.queue', id=entry['id'])).get_data(as_text=True)
        assert 'PLACEMARKER' not in page, "Never shown, whatever the service"
        assert 'change detection is fantastic' in page
        if style == 'htmlcolor':
            assert '>HTML Color<' in page

        # Sent as it is: what a send would give the service is what is stored, to the letter
        loaded = handler.peek(entry['id'])
        loaded['notification_urls'] = ['null://']
        sent = process_notification(loaded, datastore)
        assert sent[0]['body'] == body and sent[0]['title'] == detail['title']

    by_type = {e['type']: handler.get_item(e['id'])['body'] for e in queued}
    if style == 'htmlcolor':
        # The colours, as markup the e-mail shows
        assert '<span style=' in by_type['mailtos'] and 'change detection is fantastic</span>' in by_type['mailtos']
    if style == 'text':
        assert '<span' not in by_type['mailtos'] and '(into) Example text: change detection is fantastic' in by_type['mailtos']
    datastore.data['settings']['application']['notification_format'] = 'text'


def test_check_filters_refuse_a_notification_before_it_is_sent(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    """notification_delivery/check_filters/: every notification passes every filter there, when it is queued and
    again right before it is sent. One that is refused is not sent and not retried: straight to failed, with what
    to do about it."""
    from changedetectionio.diff import CHANGED_PLACEMARKER_CLOSED, CHANGED_PLACEMARKER_OPEN
    from changedetectionio.notification import handler as notification_handler
    from changedetectionio.notification.handler import process_notification
    from changedetectionio.notification_delivery import NotificationHardFail, check_filters
    datastore = live_server.app.config['DATASTORE']
    monkeypatch.setenv('NOTIFICATION_RETRY_DELAYS', '60,300')

    # The filters are the files of that directory
    assert 'PlacemarkersNotPresent' in [type(f).__name__ for f in check_filters.load_filters()]

    # 1. Refused when it is queued. (Made on purpose: a notification that was not prepared properly)
    marked = f"Price {CHANGED_PLACEMARKER_OPEN}10{CHANGED_PLACEMARKER_CLOSED}"
    real_render = notification_handler.render_notification_tokens

    def badly_prepared(n_object, ds):
        prepared = real_render(n_object, ds)
        for finished in prepared:
            finished['body'] = marked
        return prepared
    monkeypatch.setattr(notification_handler, 'render_notification_tokens', badly_prepared)
    handler.put(_n_object(None, ['json://first.example/']))
    monkeypatch.setattr(notification_handler, 'render_notification_tokens', real_render)

    assert handler.notification_q.empty() and handler.list_queued() == [], "Never on its way out"
    failed = handler.list_failed()
    assert len(failed) == 1 and failed[0]['attempts'] == 1, "Not retried, whatever attempts there are"
    detail = handler.get_item(failed[0]['id'])
    assert 'still has internal markers in it' in detail['attempts_log'][0]['error']
    assert 'Edit it to take them out' in detail['attempts_log'][0]['error']
    page = client.get(url_for('settings.notifications.queue', id=failed[0]['id'])).get_data(as_text=True)
    assert 'still has internal markers in it' in page

    # 2. And right before it is sent, whatever way it got there: taken out by hand, it goes; put back, it does not
    assert handler.update_item(failed[0]['id'], body='Price 10')
    assert handler.replay(failed[0]['id'])
    item = handler.notification_q.get()
    loaded = handler.load(item)
    loaded['notification_urls'] = ['null://']
    assert process_notification(loaded, datastore)[0]['body'] == 'Price 10'
    loaded['notification_body'] = marked
    with pytest.raises(NotificationHardFail):
        process_notification(loaded, datastore)
    # What the runner then does with it
    handler.failed(item, NotificationHardFail('markers', user_message='Take them out'))
    assert handler.list_queued() == [] and len(handler.list_failed()) == 1

    # A title is plain text for every service, also the one that is given the markers in its body
    loaded['notification_body'] = 'Price 10'
    loaded['notification_title'] = marked
    loaded['sender_takes_diff_markers'] = True
    with pytest.raises(NotificationHardFail):
        process_notification(loaded, datastore)

    # 3. Another check is another filter, nothing else has to know: here one that refuses where it goes
    class NotToThere(check_filters.NotificationCheckFilter):
        def check(self, notification, ds):
            if 'forbidden.example' in notification.url:
                raise NotificationHardFail('Not allowed', user_message='Notifications are not sent to forbidden.example')
    monkeypatch.setattr(check_filters, '_filters', check_filters.load_filters() + [NotToThere()])
    handler.put(_n_object(None, ['json://allowed.example/', 'json://forbidden.example/hook']))
    assert [e['type'] for e in handler.list_queued()] == ['json'] and len(handler.list_failed()) == 2
    refused = handler.get_item(handler.list_failed()[0]['id'])
    assert refused['attempts_log'][0]['error'] == 'Notifications are not sent to forbidden.example'
    # ... also for one sent without the queue
    direct = _n_object(None, ['json://forbidden.example/hook'])
    with pytest.raises(NotificationHardFail):
        process_notification(direct, datastore)


def test_private_address_is_refused_for_every_service_and_kept_as_failed(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    """ALLOW_IANA_RESTRICTED_ADDRESSES=false is for every notification service, not only our own get:// post:// ones:
    whatever a service would connect to, a private or reserved address is refused where the connection is made.
    Such a notification is not lost and not retried, it is kept as failed with what to change."""
    import http.server
    from changedetectionio.notification.handler import process_notification
    from changedetectionio.notification_delivery import IANARestrictedHardFail, NotificationHardFail
    datastore = live_server.app.config['DATASTORE']
    monkeypatch.setenv('NOTIFICATION_RETRY_DELAYS', '60,300')
    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY', 'all_proxy'):
        monkeypatch.delenv(name, raising=False)

    # Something on the private network that a notification must not be able to reach
    hits = []

    class InternalService(http.server.BaseHTTPRequestHandler):
        def _reply(self):
            hits.append(f"{self.command} {self.path}")
            self.rfile.read(int(self.headers.get('Content-Length') or 0))
            self.send_response(200)
            self.send_header('Content-Length', '0')
            self.end_headers()
        do_GET = do_POST = _reply

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), InternalService)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def send_as_the_runner_does(url):
        handler.put(_n_object(None, [url]))
        item = handler.notification_q.get()
        try:
            process_notification(handler.load(item), datastore)
        except Exception as e:
            handler.failed(item, e)
            return e
        handler.sent(item)
        return None

    try:
        # tests/conftest.py allows private addresses for the other tests, this is the locked-down default
        monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')
        urls = [f"json://127.0.0.1:{port}/hook",           # services of the notification library, not ours
                f"form://localhost:{port}/hook",           # ..by a name for it
                f"xml://127.0.0.1:{port}/hook",
                f"ntfy://127.0.0.1:{port}/a-topic",
                f"gotify://127.0.0.1:{port}/a-token",
                f"mailto://someuser:somepass@127.0.0.1:{port}?from=cdio@example.com&to=someone@example.com",
                f"post://127.0.0.1:{port}/hook"]           # ..and our own
        for count, url in enumerate(urls, start=1):
            error = send_as_the_runner_does(url)
            assert isinstance(error, IANARestrictedHardFail), f"{url.split(':')[0]} was not refused as a private address: {error!r}"
            assert isinstance(error, NotificationHardFail)
            assert handler.list_queued() == [], "Not kept for another attempt, waiting does not fix it"
            failed = handler.list_failed()
            assert len(failed) == count and failed[0]['attempts'] == 1
            reason = handler.get_item(failed[0]['id'])['attempts_log'][0]['error']
            assert 'private or reserved address' in reason
            assert 'ALLOW_NOTIFICATION_DESTINATION_IANA_PRIVATE=true' in reason and 'ALLOW_IANA_RESTRICTED_ADDRESSES=true' in reason
            # Nothing of where it goes is in the reason, a notification URL has passwords and tokens in it
            assert '127.0.0.1' not in reason and 'localhost' not in reason and str(port) not in reason and 'somepass' not in reason
        assert hits == [], "Refused, yet the private address was contacted"

        page = client.get(url_for('settings.notifications.queue', id=handler.list_failed()[0]['id'])).get_data(as_text=True)
        assert 'private or reserved address' in page and 'ALLOW_NOTIFICATION_DESTINATION_IANA_PRIVATE=true' in page

        # One that fails for another reason is still an ordinary failure, tried again later
        error = send_as_the_runner_does('json://this-does-not-resolve.invalid/hook')
        assert error is not None and not isinstance(error, NotificationHardFail)
        assert len(handler.list_queued()) == 1 and len(handler.list_failed()) == len(urls)
        handler.delete(handler.list_queued()[0]['id'])

        # The operator allows private addresses for notifications only: "Send again" on a failed one now delivers
        # it, a service of the notification library and one of our own
        monkeypatch.setenv('ALLOW_NOTIFICATION_DESTINATION_IANA_PRIVATE', 'true')
        for service in ('json', 'post'):
            failed_one = [e for e in handler.list_failed() if e['type'] == service][0]
            assert handler.replay(failed_one['id'])
            item = handler.notification_q.get()
            process_notification(handler.load(item), datastore)
            handler.sent(item)
        assert [hit.split('?')[0] for hit in hits] == ['POST /hook', 'POST /hook']
        assert len(handler.list_failed()) == len(urls) - 2
        # ..and it is for notifications only, a watch still may not fetch from there
        from changedetectionio.validate_url import is_fetch_url_allowed
        assert not is_fetch_url_allowed(f"http://127.0.0.1:{port}/")[0]

        # Only some hosts are allowed: this one is delivered, another private one is still refused
        monkeypatch.delenv('ALLOW_NOTIFICATION_DESTINATION_IANA_PRIVATE')
        monkeypatch.setenv('ALLOW_IANA_PRIVATE_HOSTS', 'localhost')
        for service in ('json', 'post'):
            assert send_as_the_runner_does(f"{service}://localhost:{port}/listed") is None
            assert isinstance(send_as_the_runner_does(f"{service}://127.0.0.1:{port}/hook"), IANARestrictedHardFail)
        assert [hit.split('?')[0] for hit in hits[2:]] == ['POST /listed', 'POST /listed']
        del hits[2:]
        monkeypatch.delenv('ALLOW_IANA_PRIVATE_HOSTS')

        # Allowed for everything allows it too
        monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'true')
        assert send_as_the_runner_does(f"json://127.0.0.1:{port}/hook") is None
        assert [hit.split('?')[0] for hit in hits] == ['POST /hook'] * 3
    finally:
        server.shutdown()
        server.server_close()


def test_every_try_is_in_the_list_and_anything_can_be_deleted(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    """The list shows each attempt of a notification as a line of its own under it, with what went wrong in one
    line and not the sender's whole log. And every notification can be deleted from its menu, whatever became of
    it - but for one that is being sent."""
    monkeypatch.setenv('NOTIFICATION_RETRY_DELAYS', '3600,3600')
    log = ("2026-11-29 16:26:57,462 - DEBUG - Connecting to remote SMTP server...\n"
           "2026-11-29 16:27:12,533 - WARNING - Connection error while submitting email to \"mail.example\"\n"
           "2026-11-29 16:27:12,534 - DEBUG - E-Mail send() completed in 15.07s.")
    handler.put(_n_object(None, ['json://first.example/', 'json://second.example/', 'json://third.example/']))
    retried, delivered, sending = (handler.notification_q.get() for _ in range(3))
    handler.failed(retried, Exception(log))
    handler.failed({'spool_file': _names(handler, 'queue')[0]}, Exception(log.replace('16:2', '16:4')))
    handler.load(delivered)
    handler.sent(delivered)

    page = client.get(url_for('settings.notifications.queue')).get_data(as_text=True)
    tries = page.split('class="nq-tries"')[1].split('</ol>')[0]
    assert tries.count('<li>') == 2 and 'Attempt 1' in tries and 'Attempt 2' in tries
    assert 'Connection error while submitting email to' in tries
    assert 'Connecting to remote SMTP server' not in tries and '2026-11-29 16:27:12,533' not in tries
    # The detail has the line, and the whole log folded away under it
    retried_id = handler.list_queued()[0]['id']
    detail = client.get(url_for('settings.notifications.queue', id=retried_id)).get_data(as_text=True)
    assert 'class="nq-attempt-log"' in detail and 'Connecting to remote SMTP server' in detail
    # The pause switch says what state it is in
    assert '>Not paused<' in page and '>Paused<' in page

    # Delete: one that waits, one that was delivered - not the one a runner is sending
    assert page.count('class="nq-delete"') == 3
    assert handler.load(sending)
    sending_id = [e['id'] for e in handler.list_queued() if e['sending']][0]
    assert not handler.delete(sending_id)
    for item_id in (retried_id, handler.list_sent()[0]['id']):
        res = client.post(url_for('settings.notifications.queue_item_delete', item_id=item_id), follow_redirects=True)
        assert b'Deleted.' in res.data
    assert [e['id'] for e in handler.list_queued()] == [sending_id] and handler.list_sent() == []
    # What was waiting for another attempt is gone for the runner too
    handler.requeue_due()
    assert handler.notification_q.empty()


def test_busy_file_and_network_volume_quirks(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    """A file that cannot be renamed for a moment (open elsewhere on Windows, busy or stale on NFS/SMB) is tried
    again, one that cannot be claimed at all stays in line, and a hard link whose answer was lost is not made twice."""
    import errno
    from changedetectionio.notification_delivery import FileQueued

    monkeypatch.setattr(FileQueued, '_PATIENCE', (0, 0, 0))
    real_rename, real_link = os.rename, os.link
    busy = {'left': 2}

    def rename_busy_twice(src, dst):
        if busy['left']:
            busy['left'] -= 1
            raise OSError(errno.EBUSY, 'Device or resource busy')
        return real_rename(src, dst)

    # Busy twice, then it goes through: claimed as usual
    handler.put(_n_object(None, ['json://first.example/']))
    item = handler.notification_q.get()
    monkeypatch.setattr(FileQueued.os, 'rename', rename_busy_twice)
    assert handler.load(item) is not None
    assert busy['left'] == 0
    assert FILENAME_RE.match(item['spool_file']).group('state') == 's'
    handler.sent(item)
    assert len(_names(handler, 'sent')) == 1 and not _names(handler, 'queue')

    # Never goes through: not sent now, but still in the queue and due again later (not only at the next start)
    def rename_refused(src, dst):
        raise OSError(errno.EIO, 'Input/output error')

    handler.put(_n_object(None, ['json://second.example/']))
    item = handler.notification_q.get()
    waiting_name = item['spool_file']
    monkeypatch.setattr(FileQueued.os, 'rename', rename_refused)
    assert handler.load(item) is None
    monkeypatch.setattr(FileQueued.os, 'rename', real_rename)
    assert _names(handler, 'queue') == [waiting_name]
    assert [name for _, name in handler._waiting] == [waiting_name]
    assert handler._waiting[0][0] > time.time()
    handler.requeue_due()
    assert handler.notification_q.empty()
    handler._waiting[0] = (0, waiting_name)
    handler.requeue_due()
    assert handler.notification_q.get()['spool_file'] == waiting_name
    assert handler.delete(FILENAME_RE.match(waiting_name).group('id'))
    assert not _names(handler, 'queue')

    # NFS: the link was made but its answer was lost, the one sent again says "exists". One file, not two.
    def link_answer_lost(src, dst):
        real_link(src, dst)
        raise FileExistsError(errno.EEXIST, 'File exists')

    monkeypatch.setattr(FileQueued.os, 'link', link_answer_lost)
    handler.put(_n_object(None, ['json://third.example/']))
    assert len(_names(handler, 'queue')) == 1
    assert not [name for name in os.listdir(handler._dir('queue')) if name.endswith('.tmp')]


def test_notification_file_is_synced_to_disk_before_it_has_its_name(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    """Each file is fsync'ed while it is still a .tmp, and a volume without fsync still queues"""
    from changedetectionio.notification_delivery import FileQueued

    real_fsync = os.fsync
    synced = []

    def fsync(fd):
        # What is synced is a .tmp: the name it is known by is not there yet
        assert not [name for name in _names(handler, 'queue') if name.endswith('.json')]
        synced.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(FileQueued.os, 'fsync', fsync)
    n_object = _n_object(None, ['json://first.example/'])
    n_object['screenshot'] = b'\x89PNG not really'
    handler.put(n_object)
    # The notification and its copy of the screenshot
    assert len(synced) == 2
    assert len(_names(handler, 'queue')) == 2

    def no_fsync(fd):
        raise OSError(22, 'Invalid argument')

    monkeypatch.setattr(FileQueued.os, 'fsync', no_fsync)
    handler.put(_n_object(None, ['json://second.example/']))
    assert len(_names(handler, 'queue')) == 3


def test_stopped_or_failed_halfway_leaves_nothing_sent_twice_or_left_over(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    """A notification that went out but was not moved to sent/ is not sent again at the next start, a move that
    fails halfway takes the screenshot back, and a screenshot without its notification is removed at startup."""
    from changedetectionio.notification_delivery import FileQueued
    from changedetectionio.notification_delivery.FileQueued import FileQueuedNotificationQueueHandler

    def restarted():
        h = FileQueuedNotificationQueueHandler(handler.datastore, handler.notification_q)
        h.base_path = handler.base_path
        h.start()
        return h

    def with_screenshot(url):
        n_object = _n_object(None, [url])
        n_object['screenshot'] = b'\x89PNG not really'
        return n_object

    real_replace = os.replace

    def json_cannot_be_moved(src, dst):
        if dst.endswith('.json') and os.path.dirname(src) != os.path.dirname(dst):
            raise OSError(5, 'Input/output error')
        return real_replace(src, dst)

    # Sent, but the move to sent/ fails: the notification and its screenshot are both still in queue/
    handler.put(with_screenshot('json://first.example/'))
    item = handler.notification_q.get()
    assert handler.load(item) is not None
    monkeypatch.setattr(FileQueued.os, 'replace', json_cannot_be_moved)
    handler.sent(item)
    monkeypatch.setattr(FileQueued.os, 'replace', real_replace)
    assert len(_names(handler, 'queue')) == 2 and not _names(handler, 'sent')
    assert FILENAME_RE.match(item['spool_file']).group('state') == 's'

    # The next start: it is in sent/ with its screenshot, and nothing is on its way out again
    h = restarted()
    assert not _names(h, 'queue')
    sent = _names(h, 'sent')
    assert len(sent) == 2 and any(name.endswith('-screenshot.png') for name in sent)
    assert h.notification_q.empty() and not h._waiting
    with open(os.path.join(h._dir('sent'), [name for name in sent if name.endswith('.json')][0])) as f:
        assert [attempt['ok'] for attempt in json.load(f)['attempts_log']] == [True]

    # One that really was interrupted (no attempt that worked) still counts as failed and is due again
    handler.put(_n_object(None, ['json://second.example/']))
    item = handler.notification_q.get()
    assert handler.load(item) is not None
    h = restarted()
    queued = [name for name in _names(h, 'queue') if name.endswith('.json')]
    assert len(queued) == 1 and FILENAME_RE.match(queued[0]).group('attempts') == '1'
    assert h.notification_q.get()['spool_file'] == queued[0]
    assert h.delete(FILENAME_RE.match(queued[0]).group('id'))

    # Screenshots that belong to no notification: gone after a start, the one that has its notification stays
    for which in ('queue', 'fail', 'sent'):
        with open(os.path.join(handler._dir(which), '1795952000000000000-1-json-none-screenshot.png'), 'wb') as f:
            f.write(b'left over')
    h = restarted()
    assert not _names(h, 'queue') and not _names(h, 'fail')
    assert _names(h, 'sent') == sent


def test_notification_looked_at_while_the_runner_moves_it(client, live_server, measure_memory_usage, datastore_path, handler, monkeypatch):
    """The runner renames a notification's file when it takes it and moves it when it is sent. Asking for that
    notification in that moment ("Send test notification" waits for its result this way) still gets it."""
    handler.put(_n_object(None, ['json://first.example/']))
    item = handler.notification_q.get()
    item_id = FILENAME_RE.match(item['spool_file']).group('id')

    real_find = handler._find
    moves = [lambda: handler.load(item), lambda: handler.sent(item)]

    def find_then_the_runner_moves_it(*args, **kwargs):
        found = real_find(*args, **kwargs)
        if moves:
            moves.pop(0)()
        return found

    monkeypatch.setattr(handler, '_find', find_then_the_runner_moves_it)
    # Found waiting, then claimed before it is read; found being sent, then moved to sent/ before it is read
    detail = handler.get_item(item_id)
    assert detail and detail['id'] == item_id
    assert detail['state'] == 'sent'
    assert detail['attempts_log'] and detail['attempts_log'][-1]['ok'] is True

    # One that is gone is None, as before
    monkeypatch.setattr(handler, '_find', real_find)
    assert handler.delete(item_id)
    assert handler.get_item(item_id) is None


def test_sent_notification_keeps_the_senders_debug_log(client, live_server, measure_memory_usage, datastore_path, handler):
    """What the sender logged while it delivered a notification is kept with that attempt and shown as its
    "Full log", for one that worked as well as one that failed."""
    from changedetectionio.notification.handler import process_notification

    datastore = live_server.app.config['DATASTORE']
    target = (url_for('test_notification_endpoint', _external=True).replace('http://', 'post://someuser:PASSs3cret@')
              + '?token=QRYs3cret&+X-Api-Key=HDRs3cret')
    handler.put(_n_object(None, [target]))
    item = handler.notification_q.get()
    n_object = handler.load(item)

    handler.sent(item, process_notification(n_object, datastore))

    sent = handler.list_sent()
    assert len(sent) == 1
    with open(os.path.join(handler._dir('sent'), [n for n in _names(handler, 'sent') if n.endswith('.json')][0])) as f:
        attempt = json.load(f)['attempts_log'][0]
    assert attempt['ok'] is True and ' - DEBUG - ' in attempt['log'], "The sender's debug lines are in the file"

    page = client.get(url_for('settings.notifications.queue', state='sent', id=sent[0]['id'])).get_data(as_text=True)
    assert 'nq-attempt-log' in page and ' - DEBUG - ' in page

    # ... and one that fails: the address it could not reach is in what the sender says, the secrets of it are not
    handler.put(_n_object(None, [target.replace('?token=', 'PATHs3cret-is-not-there?token=').replace(
        'test_notification_endpoint', 'no-such-endpoint')]))
    item = handler.notification_q.get()
    with pytest.raises(Exception) as failure:
        process_notification(handler.load(item), datastore)
    handler.failed(item, failure.value)

    everything = page + client.get(url_for('settings.notifications.queue', id=item['spool_file'].split('.')[0])).get_data(as_text=True)
    for name in _names(handler, 'queue') + _names(handler, 'sent'):
        with open(os.path.join(handler.base_path, 'queue' if name in _names(handler, 'queue') else 'sent', name)) as f:
            everything += json.dumps(json.load(f)['attempts_log'])
    assert ' - WARNING - ' in everything
    for secret in ('PASSs3cret', 'QRYs3cret', 'HDRs3cret', 'PATHs3cret'):
        assert secret not in everything


def test_notification_says_which_job_made_it(client, live_server, measure_memory_usage, datastore_path, handler):
    """Every check that is queued has an ID of its own, and each notification that check makes (one for every
    notification URL) is kept with it and shows it."""
    from changedetectionio.notification_service import create_notification_service
    from changedetectionio.queuedWatchMetaData import PrioritizedItem

    first, second = PrioritizedItem(priority=1, item={'uuid': 'a'}), PrioritizedItem(priority=1, item={'uuid': 'a'})
    job_id = first.item['job_id']
    assert job_id and job_id != second.item['job_id']
    # Put back in line, it is still the same job
    assert PrioritizedItem(priority=1000, item=first.item).item['job_id'] == job_id

    service = create_notification_service(live_server.app.config['DATASTORE'], handler.notification_q, job_id=job_id)
    service._enqueue(_n_object(None, ['json://first.example/', 'json://second.example/']))

    queued = handler.list_queued()
    assert len(queued) == 2
    assert [handler.get_item(item['id'])['job_id'] for item in queued] == [job_id, job_id]
    page = client.get(url_for('settings.notifications.queue', id=queued[0]['id'])).get_data(as_text=True)
    assert f'id="nq-job-id">{job_id}<' in page

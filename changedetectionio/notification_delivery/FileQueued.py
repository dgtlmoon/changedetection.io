"""The file queue (the default notification queue handler): the disk is the queue.

    <datastore>/notifications/
        queue/   waiting to be sent, or waiting for its next attempt
        fail/    gave up after the last attempt, kept (15 days) for a Retry or Delete
        sent/    sent, the newest 100 kept

One file per notification URL, so each is sent, retried and failed on its own (one service being down never has
another one get the notification twice):

    {time_ns}-{index}-{type}-{watch_uuid}-{random}.a{N}.t{epoch}.json     the notification
    {time_ns}-{index}-{type}-{watch_uuid}-{random}.png                    its screenshot, when it has one

    time_ns   when it was queued: a sorted directory listing is the order, and the age needs no stat()
    index     which of the notification URLs of its list this is, 1-based ("Discord #2")
    type      the service only (the URL's scheme: discord, mailtos, json ...), never more of the URL
    .a{N}     attempts made so far
    .t{epoch} in queue/ "not before", in fail/ when it failed, in sent/ when it was sent
    Everything before .a{N} is the notification's ID and never changes.

Every list is a directory listing, no file is opened for it. Nothing relies on a file's mtime.

The in-memory queue only carries {'spool_file': <filename>}; the JSON is read when it is sent, so a waiting
notification is not held in memory, and deleting the file cancels it.

A failed send is tried again after 1 minute, 5 minutes, 30 minutes and 2 hours (NOTIFICATION_RETRY_DELAYS,
seconds, comma separated), then the file goes to fail/. If a file cannot be written (disk full, permissions) the
notification is sent the plain way, it is never dropped for that.
"""
import heapq
import json
import os
import re
import secrets
import threading
import time

from loguru import logger

from . import HANDLER_FILE, NotificationQueueHandler

QUEUE_DIR = 'queue'
FAIL_DIR = 'fail'
SENT_DIR = 'sent'

_ID = r'(?P<ns>\d{10,22})-(?P<index>\d{1,4})-(?P<type>[a-z0-9]{1,40})-(?P<watch>[0-9a-f-]{36}|none)-(?P<rand>[a-z0-9]{6,16})'
ID_RE = re.compile(rf'^{_ID}$')
FILENAME_RE = re.compile(rf'^(?P<id>{_ID})\.a(?P<attempts>\d{{1,4}})\.t(?P<t>\d{{1,12}})\.json$')
_UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')

# What a JSON file can hold as it is. Exactly these types: the str subclasses the notification context starts
# with (the lazily formatted diffs) are made again from the snapshots when it is sent, not stored.
_PLAIN_TYPES = (str, int, float, bool, type(None), list, dict)


def _int_env(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def retry_delays():
    """Seconds to wait before attempt 2, 3, ... After the last one the notification goes to fail/."""
    raw = os.getenv('NOTIFICATION_RETRY_DELAYS', '60,300,1800,7200')
    try:
        return [max(0, int(v)) for v in raw.split(',') if v.strip() != '']
    except ValueError:
        return [60, 300, 1800, 7200]


def _write_json(path, data):
    # A .tmp in the same directory, then a rename: a reader never sees half a file
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, default=str)
    os.replace(tmp, path)


class FileQueuedNotificationQueueHandler(NotificationQueueHandler):
    name = HANDLER_FILE

    def __init__(self, datastore, notification_q):
        super().__init__(datastore, notification_q)
        self.base_path = os.path.join(datastore.datastore_path, 'notifications')
        self._lock = threading.Lock()
        # (not before, filename) of what waits in queue/ for its next attempt
        self._waiting = []
        self._failed_count = 0
        self._ready = False

    def _dir(self, which):
        return os.path.join(self.base_path, which)

    # ---- Startup -------------------------------------------------------------------------------------------

    def start(self):
        try:
            for which in (QUEUE_DIR, FAIL_DIR, SENT_DIR):
                os.makedirs(self._dir(which), exist_ok=True)
                # Half-written files from a crash
                for name in os.listdir(self._dir(which)):
                    if name.endswith('.tmp'):
                        self._remove(os.path.join(self._dir(which), name))
            self._prune_failed()
            now = int(time.time())
            waiting = []
            for entry in self._entries(QUEUE_DIR):
                if entry['state_at'] <= now:
                    self.notification_q.put({'spool_file': entry['filename'], 'uuid': entry['watch_uuid']})
                else:
                    waiting.append((entry['state_at'], entry['filename']))
            with self._lock:
                self._waiting = waiting
                heapq.heapify(self._waiting)
                self._failed_count = len(self._names(FAIL_DIR))
            self._ready = True
        except OSError as e:
            # Still sends: put() falls back to the in-memory queue for as long as the directory can't be used
            logger.error(f"Notification file queue could not be prepared in {self.base_path}, notifications are sent without it: {e}")

    # ---- Sending -------------------------------------------------------------------------------------------

    def put(self, n_object):
        if self.datastore.data['settings']['application'].get('all_muted', False):
            logger.debug(f"Notification blocked - all notifications are muted: {n_object.get('uuid', 'unknown')}")
            return False
        urls = [u for u in (n_object.get('notification_urls') or []) if u]
        if not urls or not self._ready:
            return self.notification_q.put(n_object)

        data, screenshot = self._plain(n_object)
        watch_uuid = n_object.get('uuid') if _UUID_RE.match(str(n_object.get('uuid') or '')) else None
        time_ns = time.time_ns()
        now = int(time.time())
        first_screenshot = None
        for index, url in enumerate(urls, start=1):
            scheme = re.sub(r'[^a-z0-9]', '', str(url).split('://', 1)[0].lower())[:40] or 'unknown'
            item_id = f"{time_ns}-{index}-{scheme}-{watch_uuid or 'none'}-{secrets.token_hex(4)}"
            filename = f"{item_id}.a0.t{now}.json"
            try:
                if screenshot:
                    png = os.path.join(self._dir(QUEUE_DIR), item_id + '.png')
                    if first_screenshot:
                        try:
                            os.link(first_screenshot, png)
                        except OSError:
                            self._write_bytes(png, screenshot)
                    else:
                        self._write_bytes(png, screenshot)
                        first_screenshot = png
                _write_json(os.path.join(self._dir(QUEUE_DIR), filename),
                            {**data, 'notification_urls': [url], 'engine': 'apprise', 'attempts_log': []})
            except (OSError, TypeError, ValueError) as e:
                # Never lost for the sake of the file: sent the plain way
                logger.error(f"Notification could not be written to {self._dir(QUEUE_DIR)}, sending it without the file queue: {e}")
                direct = type(n_object)(n_object)
                direct['notification_urls'] = [url]
                self.notification_q.put(direct)
                continue
            self.notification_q.put({'spool_file': filename, 'uuid': watch_uuid})
        return True

    @staticmethod
    def _write_bytes(path, data):
        tmp = path + '.tmp'
        with open(tmp, 'wb') as f:
            f.write(data)
        os.replace(tmp, path)

    @staticmethod
    def _plain(n_object):
        """(what goes in the JSON, the screenshot's bytes or None)"""
        data = {key: value for key, value in n_object.items() if type(value) in _PLAIN_TYPES}
        change_datetime = n_object.get('change_datetime')
        when = getattr(change_datetime, '_dt', None)
        if when is not None:
            data['change_timestamp'] = when.timestamp()
        screenshot = n_object.get('screenshot')
        return data, screenshot if isinstance(screenshot, (bytes, bytearray)) else None

    def load(self, item):
        filename = item.get('spool_file') if type(item) is dict else None
        if not filename:
            # Put on the queue as it is (no notification URLs, or the file could not be written)
            return item
        path = os.path.join(self._dir(QUEUE_DIR), filename)
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except FileNotFoundError:
            logger.debug(f"Queued notification {filename} is gone (deleted or moved), nothing to send")
            return None
        except (OSError, ValueError) as e:
            logger.error(f"Queued notification {filename} cannot be read, moved to failed: {e}")
            self._to_failed(filename, None)
            return None

        from changedetectionio.notification_service import FormattableTimestamp, NotificationContextData
        data.pop('attempts_log', None)
        data.pop('engine', None)
        change_timestamp = data.pop('change_timestamp', None)
        n_object = NotificationContextData(data)
        if change_timestamp:
            n_object['change_datetime'] = FormattableTimestamp(change_timestamp)
        # A watch's screenshot is given as the path of its file: one that is gone by now is left out, it would
        # fail the whole notification
        screenshot = n_object.get('screenshot')
        if isinstance(screenshot, str) and not os.path.isfile(screenshot):
            n_object['screenshot'] = None
        png = os.path.join(self._dir(QUEUE_DIR), FILENAME_RE.match(filename).group('id') + '.png') if FILENAME_RE.match(filename) else None
        if png and os.path.isfile(png):
            try:
                with open(png, 'rb') as f:
                    n_object['screenshot'] = f.read()
            except OSError:
                pass
        return n_object

    def sent(self, item, sent_objs=None):
        filename = item.get('spool_file') if type(item) is dict else None
        parsed = FILENAME_RE.match(filename or '')
        if not parsed:
            return
        now = int(time.time())
        self._record_attempt(os.path.join(self._dir(QUEUE_DIR), filename), {'at': now, 'ok': True})
        self._move(QUEUE_DIR, filename, SENT_DIR, f"{parsed.group('id')}.a{int(parsed.group('attempts')) + 1}.t{now}.json")
        self._prune_sent()

    def failed(self, item, error):
        filename = item.get('spool_file') if type(item) is dict else None
        parsed = FILENAME_RE.match(filename or '')
        if not parsed:
            return
        now = int(time.time())
        attempts = int(parsed.group('attempts')) + 1
        self._record_attempt(os.path.join(self._dir(QUEUE_DIR), filename), {'at': now, 'ok': False, 'error': str(error)[:4000]})
        delays = retry_delays()
        if attempts <= len(delays):
            not_before = now + delays[attempts - 1]
            new_name = f"{parsed.group('id')}.a{attempts}.t{not_before}.json"
            try:
                os.replace(os.path.join(self._dir(QUEUE_DIR), filename), os.path.join(self._dir(QUEUE_DIR), new_name))
            except OSError as e:
                logger.error(f"Queued notification {filename} could not be kept for another attempt: {e}")
                return
            with self._lock:
                heapq.heappush(self._waiting, (not_before, new_name))
            logger.info(f"Notification {parsed.group('id')} failed (attempt {attempts}), next attempt in {delays[attempts - 1]}s")
        else:
            self._to_failed(filename, attempts)
            logger.warning(f"Notification {parsed.group('id')} failed {attempts} times, moved to the failed list")

    def requeue_due(self):
        now = time.time()
        due = []
        with self._lock:
            while self._waiting and self._waiting[0][0] <= now:
                due.append(heapq.heappop(self._waiting)[1])
        for filename in due:
            parsed = FILENAME_RE.match(filename)
            self.notification_q.put({'spool_file': filename, 'uuid': parsed.group('watch') if parsed else None})

    # ---- Files ---------------------------------------------------------------------------------------------

    @staticmethod
    def _remove(path):
        try:
            os.remove(path)
        except OSError:
            pass

    @staticmethod
    def _record_attempt(path, attempt):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            data.setdefault('attempts_log', []).append(attempt)
            _write_json(path, data)
        except (OSError, ValueError) as e:
            logger.debug(f"Could not record the attempt in {path}: {e}")

    def _move(self, from_dir, filename, to_dir, new_name):
        parsed = FILENAME_RE.match(filename)
        try:
            # The screenshot first: a JSON never arrives somewhere without it
            png = os.path.join(self._dir(from_dir), parsed.group('id') + '.png')
            if os.path.isfile(png):
                os.replace(png, os.path.join(self._dir(to_dir), parsed.group('id') + '.png'))
            os.replace(os.path.join(self._dir(from_dir), filename), os.path.join(self._dir(to_dir), new_name))
            return True
        except OSError as e:
            logger.error(f"Notification {filename} could not be moved to {to_dir}/: {e}")
            return False

    def _to_failed(self, filename, attempts):
        parsed = FILENAME_RE.match(filename)
        if not parsed:
            # Not one of ours by its name: kept, under a name that says so
            try:
                os.replace(os.path.join(self._dir(QUEUE_DIR), filename), os.path.join(self._dir(FAIL_DIR), filename + '.bad'))
            except OSError:
                pass
            return
        attempts = int(parsed.group('attempts')) if attempts is None else attempts
        if self._move(QUEUE_DIR, filename, FAIL_DIR, f"{parsed.group('id')}.a{attempts}.t{int(time.time())}.json"):
            with self._lock:
                self._failed_count += 1

    def _names(self, which):
        try:
            return [name for name in os.listdir(self._dir(which)) if FILENAME_RE.match(name)]
        except OSError:
            return []

    def _entries(self, which, newest_first=False):
        now = time.time()
        entries = []
        for name in sorted(self._names(which), reverse=newest_first):
            parsed = FILENAME_RE.match(name)
            queued_at = int(parsed.group('ns')) / 1e9
            entries.append({
                'id': parsed.group('id'),
                'filename': name,
                'age': max(0, int(now - queued_at)),
                'queued_at': int(queued_at),
                'state_at': int(parsed.group('t')),
                'type': parsed.group('type'),
                'index': int(parsed.group('index')),
                'watch_uuid': None if parsed.group('watch') == 'none' else parsed.group('watch'),
                'attempts': int(parsed.group('attempts')),
            })
        return entries

    def _prune_sent(self):
        keep = max(0, _int_env('NOTIFICATION_SENT_KEEP', 100))
        names = sorted(self._names(SENT_DIR))
        for name in names[:max(0, len(names) - keep)]:
            self._remove_item(SENT_DIR, name)

    def _prune_failed(self):
        older_than = time.time() - max(1, _int_env('NOTIFICATION_FAILED_KEEP_DAYS', 15)) * 86400
        for name in self._names(FAIL_DIR):
            if int(FILENAME_RE.match(name).group('t')) < older_than:
                self._remove_item(FAIL_DIR, name)

    def _remove_item(self, which, filename):
        parsed = FILENAME_RE.match(filename)
        self._remove(os.path.join(self._dir(which), filename))
        if parsed:
            self._remove(os.path.join(self._dir(which), parsed.group('id') + '.png'))

    def _find(self, item_id, dirs=(QUEUE_DIR, FAIL_DIR, SENT_DIR)):
        """(directory, filename) of a notification by its ID, (None, None) when it is nowhere. The ID is matched
        against the names in the directories, it is never made into a path."""
        if not ID_RE.match(item_id or ''):
            return None, None
        for which in dirs:
            for name in self._names(which):
                if name.startswith(item_id + '.a'):
                    return which, name
        return None, None

    # ---- The lists -----------------------------------------------------------------------------------------

    @staticmethod
    def _public(entries):
        return [{key: value for key, value in entry.items() if key != 'filename'} for entry in entries]

    def list_queued(self):
        return self._public(self._entries(QUEUE_DIR))

    def list_failed(self):
        entries = self._entries(FAIL_DIR, newest_first=True)
        # The list was just read from the disk, so the count of the menu is right again whatever happened by hand
        with self._lock:
            self._failed_count = len(entries)
        return self._public(entries)

    def list_sent(self):
        return self._public(self._entries(SENT_DIR, newest_first=True))

    def failed_count(self):
        return self._failed_count

    def get_item(self, item_id):
        which, filename = self._find(item_id)
        if not filename:
            return None
        entry = next(e for e in self._entries(which) if e['filename'] == filename)
        try:
            with open(os.path.join(self._dir(which), filename), 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        from changedetectionio.notification.masking import mask_notification_url
        urls = data.get('notification_urls') or []
        item = {key: value for key, value in entry.items() if key != 'filename'}
        item.update({
            'state': {QUEUE_DIR: 'queued', FAIL_DIR: 'failed', SENT_DIR: 'sent'}[which],
            'title': data.get('notification_title'),
            'body': data.get('notification_body'),
            'format': data.get('notification_format'),
            'watch_url': data.get('watch_url'),
            'url_masked': mask_notification_url(urls[0]) if urls else None,
            'attempts_log': data.get('attempts_log') or [],
            'has_screenshot': os.path.isfile(os.path.join(self._dir(which), entry['id'] + '.png')),
        })
        return item

    def retry(self, item_id):
        which, filename = self._find(item_id, dirs=(FAIL_DIR,))
        if not filename:
            return False
        new_name = f"{item_id}.a0.t{int(time.time())}.json"
        if not self._move(FAIL_DIR, filename, QUEUE_DIR, new_name):
            return False
        with self._lock:
            self._failed_count = max(0, self._failed_count - 1)
        parsed = FILENAME_RE.match(new_name)
        self.notification_q.put({'spool_file': new_name, 'uuid': None if parsed.group('watch') == 'none' else parsed.group('watch')})
        return True

    def delete(self, item_id):
        which, filename = self._find(item_id, dirs=(FAIL_DIR,))
        if not filename:
            return False
        self._remove_item(FAIL_DIR, filename)
        with self._lock:
            self._failed_count = max(0, self._failed_count - 1)
        return True

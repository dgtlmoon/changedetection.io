"""The file queue (the default notification queue handler): the disk is the queue.

    <datastore>/notifications/
        queue/   waiting to be sent, or waiting for its next attempt
        fail/    gave up after the last attempt, kept (31 days) for a Retry or Delete
        sent/    sent, the newest 100 kept

One file per notification URL, so each is sent, retried and failed on its own (one service being down never has
another one get the notification twice):

    {time_ns}-{index}-{type}-{watch_uuid}-{random}.a{N}.t{epoch}.json     the notification
    {time_ns}-{index}-{type}-{watch_uuid}-screenshot.png                  its own copy of the screenshot, when it has one

    time_ns   when it was queued: a sorted directory listing is the order, and the age needs no stat().
              Never given out twice (a lock and a counter, see _unique_time_ns()), and a file is only ever
              created under a name that is not there yet, so one notification can never overwrite another.
    index     which of the notification URLs of its list this is, 1-based ("Discord #2")
    type      the service only (the URL's scheme: discord, mailtos, json ...), never more of the URL
    .a{N}     attempts made so far
    .t{epoch} in queue/ "not before", in fail/ when it failed, in sent/ when it was sent
    .s{epoch} instead of .t, in queue/: being sent since then (claimed by a runner). One that is still there at
              startup was being sent when the application stopped: that counts as a failed attempt.
    .h{epoch} instead of .t, in fail/: failed then with a NotificationHardFail. Queued once more at startup, at
              NOTIFICATION_HARD_FAIL_START_RETRIES (3) starts at most.
    Everything before .a{N} is the notification's ID and never changes.

Every list is a directory listing, no file is opened for it. Nothing relies on a file's mtime.

What is queued is the finished notification: every token of its title, body and URL is filled in when it is
queued, not when it is sent. So what is looked at, edited or retried hours later is exactly what goes out, and a
template that cannot be made fails straight away (into fail/, to be fixed there) instead of at every attempt.

The in-memory queue only carries {'spool_file': <filename>}; the JSON is read when it is sent, so a waiting
notification is not held in memory, and deleting the file cancels it.

A failed send is tried again after 1 minute, 5 minutes, 30 minutes and 2 hours (NOTIFICATION_RETRY_DELAYS,
seconds, comma separated), then the file goes to fail/. A NotificationHardFail (something waiting cannot fix)
goes there straight away, and is tried once more when the application starts (at the next 3 starts, then no more,
NOTIFICATION_HARD_FAIL_START_RETRIES): what it needs (an environment variable, a setting) is usually changed with
a restart. If a file cannot be written (disk nearly full, permissions) the notification is sent
the plain way, it is never dropped for that.

The screenshot is copied when the notification is queued (a watch's screenshot file is overwritten by its next
check), so a retry hours later still attaches the one that belongs to it.

notifications.log in the same directory has one line per attempt (NOTIFICATION_LOG=off for none): the time with
the system's UTC offset, how it went, and where it went only as far as is safe to write down (the service and the
host of the notification URL, nothing else of it). At ROTATE_NOTIFICATION_LOG_MB (5, 0 for never) it becomes
notifications.log.1, the one before that .2, and so on up to .10.
"""
import errno
import heapq
import json
import os
import re
import secrets
import shutil
import threading
import time
from urllib.parse import quote

from loguru import logger

from changedetectionio.notification.masking import trim_sender_log

from . import (HANDLER_FILE, STATE_FAILED, STATE_QUEUED, STATE_SENT, STATES, NotificationHardFail, NotificationPage,
               NotificationQuery, NotificationQueueHandler)

QUEUE_DIR = 'queue'
FAIL_DIR = 'fail'
SENT_DIR = 'sent'
STATE_DIRS = {STATE_QUEUED: QUEUE_DIR, STATE_FAILED: FAIL_DIR, STATE_SENT: SENT_DIR}
# In fail/: when the failed list was last looked at, see acknowledge_failed()
SEEN_MARKER = '.seen'

# What a notification's name and its screenshot's name both start with
_ID_START = r'(?P<ns>\d{10,22})-(?P<index>\d{1,4})-(?P<type>[a-z0-9]{1,40})-(?P<watch>[0-9a-f-]{36}|none)'
_ID = rf'{_ID_START}-(?P<rand>[a-z0-9]{{6,16}})'
ID_RE = re.compile(rf'^{_ID}$')
FILENAME_RE = re.compile(rf'^(?P<id>{_ID})\.a(?P<attempts>\d{{1,4}})\.(?P<state>[tsh])(?P<t>\d{{1,12}})\.json$')
SCREENSHOT_EXTENSIONS = ('.png', '.jpeg', '.jpg', '.webp')
# A notification's copy of the screenshot: the notification's ID with "screenshot" where its random part is.
# Made from the same parts as FILENAME_RE and from SCREENSHOT_EXTENSIONS, see _screenshot_prefix()
_SCREENSHOT_EXTENSIONS_RE = '|'.join(re.escape(extension) for extension in SCREENSHOT_EXTENSIONS)
SCREENSHOT_RE = re.compile(rf'^(?P<prefix>{_ID_START}-screenshot)(?P<extension>{_SCREENSHOT_EXTENSIONS_RE})$')
# Less free space than this where the queue is kept: nothing more is written, notifications are sent the plain way
MIN_FREE_BYTES = 50 * 1024 * 1024
_UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')

# What a JSON file can hold as it is. Exactly these types: the str subclasses the notification context starts
# with (the lazily formatted diffs) are made again from the snapshots when it is sent, not stored.
_PLAIN_TYPES = (str, int, float, bool, type(None), list, dict)


def _int_env(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def failed_keep_days():
    """How long a notification stays in fail/"""
    return max(1, _int_env('NOTIFICATION_FAILED_KEEP_DAYS', 31))


def retry_delays():
    """Seconds to wait before attempt 2, 3, ... After the last one the notification goes to fail/."""
    raw = os.getenv('NOTIFICATION_RETRY_DELAYS', '60,300,1800,7200')
    try:
        return [max(0, int(v)) for v in raw.split(',') if v.strip() != '']
    except ValueError:
        return [60, 300, 1800, 7200]


def hard_fail_start_retries():
    """At how many starts of the application a NotificationHardFail is tried again, 0 for never."""
    return max(0, _int_env('NOTIFICATION_HARD_FAIL_START_RETRIES', 3))


# Errors that pass by themselves. On Windows a file that anything else has open (someone reading it, a virus
# scanner, an indexer) cannot be renamed or removed for that moment. On a network volume (NFS, SMB) a file can be
# busy, or its handle stale, for a moment.
_PASSING_WINERRORS = (5, 32, 33)
_PASSING_ERRNOS = (errno.EBUSY, errno.ESTALE, errno.EAGAIN, errno.ETIMEDOUT)
_PATIENCE = (0.02, 0.05, 0.1, 0.2, 0.4)
# A queued notification that could not be taken for sending is tried again after this many seconds
CLAIM_RETRY_SECONDS = 60
# The most that is kept of one attempt's error or sender log
ATTEMPT_LOG_MAX_CHARS = 2000


def _patiently(operation, *args):
    """operation(*args) (a rename, a replace, a remove), tried again for a little under a second when it fails
    with something that passes by itself. Everything else is raised straight away."""
    for wait in _PATIENCE + (None,):
        try:
            return operation(*args)
        except OSError as e:
            passing = getattr(e, 'winerror', None) in _PASSING_WINERRORS or e.errno in _PASSING_ERRNOS
            if wait is None or not passing:
                raise
            time.sleep(wait)


def _to_disk(f):
    """This one file's content on the disk (an fsync of the file, not of the filesystem) before it gets its name:
    after a power cut the name is never there with an empty file behind it."""
    try:
        f.flush()
        os.fsync(f.fileno())
    except OSError as e:
        # Some network and FUSE volumes have no fsync: written as before
        logger.trace(f"No fsync for {getattr(f, 'name', f)}: {e}")


def _write_json(path, data):
    # A .tmp in the same directory, then a rename: a reader never sees half a file
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, default=str)
        _to_disk(f)
    _patiently(os.replace, tmp, path)


def _same_file(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


_time_ns_lock = threading.Lock()
_last_time_ns = 0


def _unique_time_ns():
    """The time in nanoseconds, never the same twice in this process: two notifications queued in the same instant
    (several workers, a coarse clock) still get different names."""
    global _last_time_ns
    with _time_ns_lock:
        now = time.time_ns()
        if now <= _last_time_ns:
            now = _last_time_ns + 1
        _last_time_ns = now
        return now


_create_lock = threading.Lock()
# notifications.log is rotated and written by one thread at a time
_log_lock = threading.Lock()
# How many rotated notifications.log.N are kept, the oldest is dropped
LOG_FILES_KEPT = 10


def _rotate_log(path):
    """notifications.log -> .1 -> .2 ... once it is over ROTATE_NOTIFICATION_LOG_MB (0: it is never rotated)"""
    max_bytes = max(0, _int_env('ROTATE_NOTIFICATION_LOG_MB', 5)) * 1024 * 1024
    if not max_bytes or not os.path.isfile(path) or os.path.getsize(path) <= max_bytes:
        return
    for n in range(LOG_FILES_KEPT - 1, 0, -1):
        if os.path.isfile(f"{path}.{n}"):
            os.replace(f"{path}.{n}", f"{path}.{n + 1}")
    os.replace(path, f"{path}.1")


def _create_file(path, write):
    """Create `path` with what write(tmp_path) writes. Raises FileExistsError when there is a file of that name
    already, it is never overwritten."""
    tmp = path + '.tmp'
    write(tmp)
    # (opened for writing: Windows has no fsync for a file opened to read)
    with open(tmp, 'rb+') as f:
        _to_disk(f)
    try:
        try:
            # A hard link only succeeds when the name is free, and the file is complete the moment it has the name
            os.link(tmp, path)
            return
        except FileExistsError:
            # On a network volume the answer to a link that was made can be lost, and the one sent again finds
            # the name taken: by this very file, so it was made
            if _same_file(tmp, path):
                return
            raise
        except OSError:
            # No hard links here (some network and FUSE volumes): look and rename, with nobody else in between
            with _create_lock:
                if os.path.exists(path):
                    raise FileExistsError(path)
                _patiently(os.replace, tmp, path)
    finally:
        try:
            _patiently(os.remove, tmp)
        except OSError:
            pass


def _write_json_new(path, data):
    def write(tmp):
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, default=str)
    _create_file(path, write)


def _screenshot_prefix(parsed):
    """The start of the name of a notification's screenshot, from its own name: everything of the ID but the
    random part."""
    return f"{parsed.group('ns')}-{parsed.group('index')}-{parsed.group('type')}-{parsed.group('watch')}-screenshot"


class FileQueuedNotificationQueueHandler(NotificationQueueHandler):
    name = HANDLER_FILE
    can_pause = True

    def __init__(self, datastore, notification_q):
        super().__init__(datastore, notification_q)
        # What send_now() let out while sending is paused, for the runner
        self._released = []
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
            self._unclaim_interrupted()
            self._requeue_hard_failed()
            self._remove_orphaned_screenshots()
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
            self._recount_failed()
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

        try:
            usage = shutil.disk_usage(self.base_path)
            # (a total of 0 is a volume that does not say how big it is, as some network and FUSE ones don't)
            if usage.total and usage.free < MIN_FREE_BYTES:
                logger.error(f"Less than {MIN_FREE_BYTES // (1024 * 1024)}MB free in {self.base_path}, notifications are sent without the file queue")
                return self.notification_q.put(n_object)
        except OSError:
            pass

        # Finished now, for each URL: what waits is what that service is given, every token filled in and marked
        # up the way that service takes it
        render_error = None
        prepared = None
        try:
            from changedetectionio.notification.handler import apply_system_notification_defaults, render_notification_tokens
            apply_system_notification_defaults(n_object, self.datastore)
            # The notification style it is made in, by its name ('htmlcolor', 'text' ...): a watch left on
            # "System default" is the system's at this moment, kept so that the file says which that was
            from changedetectionio.notification import (USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH,
                                                        default_notification_format)
            style = n_object.get('notification_format')
            if not style or style == USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH:
                style = self.datastore.data['settings']['application'].get('notification_format') or default_notification_format
            n_object['notification_style_used'] = style
            prepared = render_notification_tokens(n_object, self.datastore)
            urls = [p['url'] for p in prepared]
            if not urls:
                return True
        except Exception as e:
            render_error = f"This notification could not be made from its template: {e}"
            logger.error(f"Notification for {n_object.get('uuid', 'unknown')}: {render_error}")

        data, screenshot, screenshot_name = self._plain(n_object)
        watch_uuid = n_object.get('uuid') if _UUID_RE.match(str(n_object.get('uuid') or '')) else None
        now = int(time.time())
        first_screenshot = None
        queued_ids = []
        for index, url in enumerate(urls, start=1):
            scheme = re.sub(r'[^a-z0-9]', '', str(url).split('://', 1)[0].lower())[:40] or 'unknown'
            item_data = data
            refused = None
            if prepared:
                finished = prepared[index - 1]
                item_data = dict(data, notification_title=finished['title'], notification_body=finished['body'],
                                 apprise_input_format=finished['apprise_input_format'],
                                 url_output_format=finished['url_output_format'],
                                 sender_takes_diff_markers=finished['sender_takes_diff_markers'], tokens_rendered=True)
                # The checks every notification has to pass (check_filters/): one that fails is kept as failed
                # with the reason, straight away
                try:
                    from .check_filters import NotificationToCheck, run_check_filters
                    run_check_filters(NotificationToCheck(url=url, title=finished['title'], body=finished['body'],
                                                          sender_takes_diff_markers=finished['sender_takes_diff_markers'],
                                                          watch_uuid=watch_uuid), self.datastore)
                except NotificationHardFail as e:
                    refused = e
            try:
                filename = self._write_notification(item_data, url, index, scheme, watch_uuid, now,
                                                    screenshot, screenshot_name, first_screenshot)
                if screenshot and first_screenshot is None:
                    first_screenshot = self._screenshot_path(QUEUE_DIR, FILENAME_RE.match(filename))
            except (OSError, TypeError, ValueError) as e:
                # Never lost for the sake of the file: sent the plain way
                logger.error(f"Notification could not be written to {self._dir(QUEUE_DIR)}, sending it without the file queue: {e}")
                direct = type(n_object)(n_object)
                direct.update({key: value for key, value in item_data.items() if key in (
                    'notification_title', 'notification_body', 'apprise_input_format', 'url_output_format', 'tokens_rendered')})
                direct['notification_urls'] = [url]
                self.notification_q.put(direct)
                continue
            queued_ids.append(FILENAME_RE.match(filename).group('id'))
            if render_error or refused:
                # Nothing a retry would fix: kept as failed with the reason, where it can be put right
                self.failed({'spool_file': filename}, refused or NotificationHardFail(render_error))
                continue
            self.notification_q.put({'spool_file': filename, 'uuid': watch_uuid})
        # For whoever wants to follow what becomes of them ("Send test notification" waits for the result)
        n_object['queued_ids'] = queued_ids
        return True

    def _write_notification(self, data, url, index, scheme, watch_uuid, now, screenshot, screenshot_name, first_screenshot):
        """One notification URL's file (and its copy of the screenshot) in queue/, under a name nothing else has.
        Returns the filename."""
        for _ in range(5):
            item_id = f"{_unique_time_ns()}-{index}-{scheme}-{watch_uuid or 'none'}-{secrets.token_hex(4)}"
            filename = f"{item_id}.a0.t{now}.json"
            parsed = FILENAME_RE.match(filename)
            stored = dict(data, notification_urls=[url], engine='apprise', attempts_log=[])
            screenshot_path = None
            # Only once it is made: until then a file of that name is somebody else's
            screenshot_made = False
            try:
                if screenshot:
                    extension = os.path.splitext(screenshot_name or '')[1].lower()
                    extension = extension if extension in SCREENSHOT_EXTENSIONS else '.png'
                    screenshot_path = os.path.join(self._dir(QUEUE_DIR), _screenshot_prefix(parsed) + extension)
                    self._copy_screenshot(screenshot, first_screenshot, screenshot_path)
                    screenshot_made = True
                    stored['screenshot_file'] = os.path.basename(screenshot_path)
                    stored['screenshot_name'] = screenshot_name
                _write_json_new(os.path.join(self._dir(QUEUE_DIR), filename), stored)
                return filename
            except FileExistsError:
                # A name that is taken (a file of another run with a clock that went back): never written over,
                # the next one is tried
                if screenshot_made:
                    self._remove(screenshot_path)
                continue
            except Exception:
                if screenshot_made:
                    self._remove(screenshot_path)
                raise
        raise OSError("No free name for the notification's file")

    @staticmethod
    def _copy_screenshot(screenshot, first_screenshot, path):
        """The notification's own copy: the same file as the first URL's (a hard link) where that can be done"""
        if first_screenshot:
            try:
                os.link(first_screenshot, path)
                return
            except FileExistsError:
                if _same_file(first_screenshot, path):
                    return
                raise
            except OSError:
                pass

        def write(tmp):
            if isinstance(screenshot, (bytes, bytearray)):
                with open(tmp, 'wb') as f:
                    f.write(screenshot)
            else:
                shutil.copyfile(screenshot, tmp)
        _create_file(path, write)

    @staticmethod
    def _plain(n_object):
        """(what goes in the JSON, the screenshot - the path of its file or its bytes - or None, the name it is
        attached under)"""
        data = {key: value for key, value in n_object.items() if type(value) in _PLAIN_TYPES and key != 'screenshot'}
        change_datetime = n_object.get('change_datetime')
        when = getattr(change_datetime, '_dt', None)
        if when is not None:
            data['change_timestamp'] = when.timestamp()
        screenshot = n_object.get('screenshot')
        if isinstance(screenshot, (bytes, bytearray)):
            return data, screenshot, 'screenshot.png'
        if isinstance(screenshot, str) and os.path.isfile(screenshot):
            return data, screenshot, os.path.basename(screenshot)
        return data, None, None

    def load(self, item):
        filename = item.get('spool_file') if type(item) is dict else None
        if not filename:
            # Put on the queue as it is (no notification URLs, or the file could not be written)
            return item
        # Claimed first, by a rename only one runner can win: .t (waiting) becomes .s (being sent since)
        parsed = FILENAME_RE.match(filename)
        if parsed:
            claimed = f"{parsed.group('id')}.a{parsed.group('attempts')}.s{int(time.time())}.json"
            try:
                _patiently(os.rename, os.path.join(self._dir(QUEUE_DIR), filename), os.path.join(self._dir(QUEUE_DIR), claimed))
            except FileNotFoundError:
                logger.debug(f"Queued notification {filename} is gone (deleted, moved or taken by another runner), nothing to send")
                return None
            except OSError as e:
                # Still there and still to be sent: back in line, not left until the next start
                logger.error(f"Queued notification {filename} could not be claimed for sending, trying again in {CLAIM_RETRY_SECONDS}s: {e}")
                with self._lock:
                    heapq.heappush(self._waiting, (int(time.time()) + CLAIM_RETRY_SECONDS, filename))
                return None
            # sent() / failed() are told about the file under the name it has now
            filename = item['spool_file'] = claimed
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
        data.pop('edits_log', None)
        data.pop('engine', None)
        change_timestamp = data.pop('change_timestamp', None)
        n_object = NotificationContextData(data)
        if change_timestamp:
            n_object['change_datetime'] = FormattableTimestamp(change_timestamp)
        # Its own copy of the screenshot, attached under the name the watch's file has
        screenshot_file = data.get('screenshot_file')
        n_object.pop('screenshot_file', None)
        screenshot_name = n_object.pop('screenshot_name', None)
        n_object['screenshot'] = None
        if screenshot_file and os.path.basename(screenshot_file) == screenshot_file:
            copy = os.path.join(self._dir(QUEUE_DIR), screenshot_file)
            if os.path.isfile(copy):
                n_object['screenshot'] = 'file://' + quote(copy) + '?name=' + quote(screenshot_name or screenshot_file)
        return n_object

    def sent(self, item, sent_objs=None):
        filename = item.get('spool_file') if type(item) is dict else None
        parsed = FILENAME_RE.match(filename or '')
        if not parsed:
            return
        now = int(time.time())
        attempt = {'at': now, 'ok': True}
        # The sender's own debug log of this send, the same for every one of sent_objs
        sender_log = next((s.get('sender_log') for s in sent_objs or [] if isinstance(s, dict) and s.get('sender_log')), None)
        if sender_log:
            attempt['log'] = trim_sender_log(sender_log, ATTEMPT_LOG_MAX_CHARS)
        url = self._record_attempt(os.path.join(self._dir(QUEUE_DIR), filename), attempt)
        self._log('SENT', parsed, int(parsed.group('attempts')) + 1, url=url)
        self._move(QUEUE_DIR, filename, SENT_DIR, f"{parsed.group('id')}.a{int(parsed.group('attempts')) + 1}.t{now}.json")
        self._prune_sent()

    def failed(self, item, error):
        filename = item.get('spool_file') if type(item) is dict else None
        parsed = FILENAME_RE.match(filename or '')
        if not parsed:
            return
        now = int(time.time())
        attempts = int(parsed.group('attempts')) + 1
        # What to do about it, where the error says (a check that refused the notification), else the error itself
        url = self._record_attempt(os.path.join(self._dir(QUEUE_DIR), filename),
                                   {'at': now, 'ok': False,
                                    'error': trim_sender_log(getattr(error, 'user_message', None) or error, ATTEMPT_LOG_MAX_CHARS,
                                                             keep_last_problem=True)})
        self._log('FAILED', parsed, attempts, error, url=url)
        delays = retry_delays()
        if isinstance(error, NotificationHardFail):
            # Nothing that waiting would fix
            self._to_failed(filename, attempts, hard=True)
            logger.warning(f"Notification {parsed.group('id')} cannot be sent ({error}), moved to the failed list")
        elif attempts <= len(delays):
            not_before = now + delays[attempts - 1]
            new_name = f"{parsed.group('id')}.a{attempts}.t{not_before}.json"
            try:
                _patiently(os.replace, os.path.join(self._dir(QUEUE_DIR), filename), os.path.join(self._dir(QUEUE_DIR), new_name))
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
            _patiently(os.remove, path)
        except OSError:
            pass

    @staticmethod
    def _record_attempt(path, attempt):
        """Returns the notification URL of the file (for the log line of this attempt), None when it could not be read"""
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            data.setdefault('attempts_log', []).append(attempt)
            _write_json(path, data)
            return (data.get('notification_urls') or [None])[0]
        except (OSError, ValueError, AttributeError) as e:
            logger.debug(f"Could not record the attempt in {path}: {e}")
        return None

    def _move(self, from_dir, filename, to_dir, new_name):
        parsed = FILENAME_RE.match(filename)
        screenshot = moved_screenshot = None
        try:
            # The screenshot first: a JSON never arrives somewhere without it
            screenshot = self._screenshot_path(from_dir, parsed)
            if screenshot:
                moved_screenshot = os.path.join(self._dir(to_dir), os.path.basename(screenshot))
                _patiently(os.replace, screenshot, moved_screenshot)
            _patiently(os.replace, os.path.join(self._dir(from_dir), filename), os.path.join(self._dir(to_dir), new_name))
            return True
        except OSError as e:
            logger.error(f"Notification {filename} could not be moved to {to_dir}/: {e}")
            if moved_screenshot and os.path.isfile(moved_screenshot):
                # The notification stayed where it was, its screenshot goes back to it
                try:
                    _patiently(os.replace, moved_screenshot, screenshot)
                except OSError as back_error:
                    logger.error(f"The screenshot of notification {filename} could not be put back in {from_dir}/: {back_error}")
            return False

    def _screenshot_path(self, which, parsed):
        """Where a notification's copy of the screenshot is in that directory, None when it has none. Its name is
        made from the notification's, no directory is searched."""
        for extension in SCREENSHOT_EXTENSIONS:
            path = os.path.join(self._dir(which), _screenshot_prefix(parsed) + extension)
            if os.path.isfile(path):
                return path
        return None

    def _unclaim_interrupted(self):
        """At startup: what was being sent (.s) when the application stopped. Whether it arrived is not known, so
        it counts as an attempt that failed and is due again now. Something that takes the application down every
        time it is sent runs out of attempts this way and ends in the failed list."""
        now = int(time.time())
        for name in self._names(QUEUE_DIR):
            parsed = FILENAME_RE.match(name)
            if parsed.group('state') != 's':
                continue
            attempts = int(parsed.group('attempts')) + 1
            sent_at = self._sent_at(os.path.join(self._dir(QUEUE_DIR), name))
            if sent_at is not None:
                # It did go out, only its move to sent/ did not happen: finished now, not sent a second time
                logger.info(f"Notification {parsed.group('id')} was sent before the application stopped, moved to sent")
                self._move(QUEUE_DIR, name, SENT_DIR, f"{parsed.group('id')}.a{attempts}.t{sent_at}.json")
                continue
            self._record_attempt(os.path.join(self._dir(QUEUE_DIR), name),
                                 {'at': now, 'ok': False, 'error': 'The application stopped while this was being sent'})
            if attempts <= len(retry_delays()):
                try:
                    _patiently(os.replace, os.path.join(self._dir(QUEUE_DIR), name),
                               os.path.join(self._dir(QUEUE_DIR), f"{parsed.group('id')}.a{attempts}.t{now}.json"))
                except OSError as e:
                    logger.error(f"Queued notification {name} could not be put back for another attempt: {e}")
            else:
                self._to_failed(name, attempts)

    def _requeue_hard_failed(self):
        """At startup: what failed with a NotificationHardFail (.h in fail/) is queued again. Those wait for
        something to be changed (an environment variable, a setting), and a restart is when that usually happens.
        One that is still refused is a hard fail again, until the next start - for hard_fail_start_retries()
        starts, after which it is a failed one like any other (.t) and stays where it is.
        Its attempts are kept, they are how many starts it has had: the first try and one per start."""
        now = int(time.time())
        retries = hard_fail_start_retries()
        for name in self._names(FAIL_DIR):
            parsed = FILENAME_RE.match(name)
            if parsed.group('state') != 'h':
                continue
            attempts = int(parsed.group('attempts'))
            if attempts > retries:
                # Given up on: kept under its failed time, for a Replay by hand or until it is old enough to go
                self._move(FAIL_DIR, name, FAIL_DIR, f"{parsed.group('id')}.a{attempts}.t{parsed.group('t')}.json")
                logger.info(f"Notification {parsed.group('id')} was refused at {retries} starts, not tried again")
            elif self._move(FAIL_DIR, name, QUEUE_DIR, f"{parsed.group('id')}.a{attempts}.t{now}.json"):
                logger.info(f"Notification {parsed.group('id')} could not be sent before this start, trying it again")

    @staticmethod
    def _sent_at(path):
        """When the notification in this file went out, None when its last attempt is not one that worked.
        sent() writes that attempt down before it moves the file."""
        try:
            with open(path, 'r', encoding='utf-8') as f:
                attempts_log = json.load(f).get('attempts_log') or []
            last = attempts_log[-1] if attempts_log else {}
            if last.get('ok') is True:
                return int(last.get('at') or time.time())
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return None

    def _remove_orphaned_screenshots(self):
        """At startup: screenshot copies whose notification is not there (the application stopped between writing
        the two, or between moving the two). Nothing else would ever remove them."""
        for which in (QUEUE_DIR, FAIL_DIR, SENT_DIR):
            try:
                names = os.listdir(self._dir(which))
            except OSError:
                continue
            wanted = {_screenshot_prefix(parsed) for parsed in map(FILENAME_RE.match, names) if parsed}
            for name in names:
                screenshot = SCREENSHOT_RE.match(name)
                if screenshot and screenshot.group('prefix') not in wanted:
                    logger.debug(f"Removing a screenshot in {which}/ that belongs to no notification: {name}")
                    self._remove(os.path.join(self._dir(which), name))

    def _log(self, result, parsed, attempts, error=None, url=None):
        """One line per attempt in notifications.log. Of the notification URL only its service and host (as in the
        application's own log), never its path, user, password or tokens."""
        if (os.getenv('NOTIFICATION_LOG') or 'on').strip().lower() in ('off', 'false', '0', 'no'):
            return
        # (%z: the UTC offset of the timezone the system, or its container, runs with)
        line = (f"{time.strftime('%Y-%m-%d %H:%M:%S%z')} {result} {parsed.group('id')} "
                f"{parsed.group('type')}#{parsed.group('index')} watch={parsed.group('watch')} attempt={attempts}")
        if url:
            from changedetectionio.notification.masking import notification_url_for_logs
            line += f" to={notification_url_for_logs(str(url))}"
        if error is not None:
            line += ' ' + ' '.join(str(error).split())[:500]
        path = os.path.join(self.base_path, 'notifications.log')
        try:
            # Two that rotate at once would have the second put the new, nearly empty log over the .1
            with _log_lock:
                try:
                    _rotate_log(path)
                except OSError:
                    # Someone has it open (Windows): it grows on, the line is still written
                    pass
                with open(path, 'a', encoding='utf-8') as f:
                    f.write(line + '\n')
        except OSError as e:
            logger.debug(f"notifications.log could not be written: {e}")

    def _to_failed(self, filename, attempts, hard=False):
        parsed = FILENAME_RE.match(filename)
        if not parsed:
            # Not one of ours by its name: kept, under a name that says so
            try:
                _patiently(os.replace, os.path.join(self._dir(QUEUE_DIR), filename), os.path.join(self._dir(FAIL_DIR), filename + '.bad'))
            except OSError:
                pass
            return
        attempts = int(parsed.group('attempts')) if attempts is None else attempts
        # hard: a NotificationHardFail, tried again when the application starts (_requeue_hard_failed())
        if self._move(QUEUE_DIR, filename, FAIL_DIR, f"{parsed.group('id')}.a{attempts}.{'h' if hard else 't'}{int(time.time())}.json"):
            with self._lock:
                self._failed_count += 1

    def _names(self, which):
        try:
            return [name for name in os.listdir(self._dir(which)) if FILENAME_RE.match(name)]
        except OSError:
            return []

    @staticmethod
    def _entry(name, now):
        """What a notification's file name says about it"""
        parsed = FILENAME_RE.match(name)
        queued_at = int(parsed.group('ns')) / 1e9
        return {
            'id': parsed.group('id'),
            'filename': name,
            'age': max(0, int(now - queued_at)),
            'queued_at': int(queued_at),
            'state_at': int(parsed.group('t')),
            'type': parsed.group('type'),
            'index': int(parsed.group('index')),
            'watch_uuid': None if parsed.group('watch') == 'none' else parsed.group('watch'),
            'attempts': int(parsed.group('attempts')),
            'sending': parsed.group('state') == 's',
        }

    def _entries(self, which, newest_first=False):
        now = time.time()
        return [self._entry(name, now) for name in sorted(self._names(which), reverse=newest_first)]

    def _prune_sent(self):
        keep = max(0, _int_env('NOTIFICATION_SENT_KEEP', 100))
        names = sorted(self._names(SENT_DIR))
        for name in names[:max(0, len(names) - keep)]:
            self._remove_item(SENT_DIR, name)

    def _prune_failed(self):
        older_than = time.time() - failed_keep_days() * 86400
        for name in self._names(FAIL_DIR):
            if int(FILENAME_RE.match(name).group('t')) < older_than:
                self._remove_item(FAIL_DIR, name)

    def _remove_item(self, which, filename):
        """Returns False when the notification's file is still there afterwards"""
        parsed = FILENAME_RE.match(filename)
        path = os.path.join(self._dir(which), filename)
        self._remove(path)
        if os.path.exists(path):
            return False
        if parsed:
            screenshot = self._screenshot_path(which, parsed)
            if screenshot:
                self._remove(screenshot)
        return True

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

    # ---- The list ------------------------------------------------------------------------------------------

    def query(self, query: NotificationQuery) -> NotificationPage:
        """Directory listings, nothing is opened: everything a row shows is in a file's name."""
        wanted = [state for state in STATES if not query.states or state in query.states]
        items, state_counts, types = [], {}, set()
        for state in STATES:
            entries = self._entries(STATE_DIRS[state])
            state_counts[state] = len(entries)
            types.update(entry['type'] for entry in entries)
            if state not in wanted:
                continue
            for entry in entries:
                if query.type and entry['type'] != query.type:
                    continue
                if query.watch_uuid and entry['watch_uuid'] != query.watch_uuid:
                    continue
                item = {key: value for key, value in entry.items() if key != 'filename'}
                item['state'] = state
                # Its latest event: when it was queued, or when it failed / was sent
                item['when'] = entry['queued_at'] if state == STATE_QUEUED else entry['state_at']
                items.append(item)
        items.sort(key=lambda item: (item['when'], item['id']), reverse=True)
        total = len(items)
        offset = max(0, query.offset or 0)
        items = items[offset:offset + query.limit] if query.limit else items[offset:]
        if query.with_attempts:
            # Only for what is on the page: the tries are in the files
            for item in items:
                which, filename = self._find(item['id'], dirs=(STATE_DIRS[item['state']],))
                item['attempts_log'] = []
                if filename:
                    try:
                        with open(os.path.join(self._dir(which), filename), 'r', encoding='utf-8') as f:
                            item['attempts_log'] = json.load(f).get('attempts_log') or []
                    except (OSError, ValueError):
                        pass
        return NotificationPage(items=items, total=total, state_counts=state_counts, types=sorted(types))

    def queued_count(self):
        return len(self._names(QUEUE_DIR))

    def failed_total(self):
        return len(self._names(FAIL_DIR))

    def retry_policy(self):
        return {'delays': retry_delays(), 'keep_days': failed_keep_days()}

    def failed_count(self):
        return self._failed_count

    def _seen_at(self):
        try:
            with open(os.path.join(self._dir(FAIL_DIR), SEEN_MARKER), 'r') as f:
                return int(f.read().strip() or 0)
        except (OSError, ValueError):
            return 0

    def _recount_failed(self):
        seen_at = self._seen_at()
        count = sum(1 for name in self._names(FAIL_DIR) if int(FILENAME_RE.match(name).group('t')) > seen_at)
        with self._lock:
            self._failed_count = count

    def acknowledge_failed(self):
        if not self._failed_count:
            return
        try:
            with open(os.path.join(self._dir(FAIL_DIR), SEEN_MARKER), 'w') as f:
                f.write(str(int(time.time())))
        except OSError as e:
            logger.debug(f"Could not note that the failed notifications were seen: {e}")
        with self._lock:
            self._failed_count = 0

    def get_item(self, item_id):
        # The runner renames the file when it takes it, and moves it when it is sent or has failed: one that is
        # under another name by the time it is opened is looked for again (it is never in a directory twice, and
        # never read from the listing a second time, so there is no moment in which it is "not there")
        for _ in range(5):
            which, filename = self._find(item_id)
            if not filename:
                return None
            try:
                with open(os.path.join(self._dir(which), filename), 'r', encoding='utf-8') as f:
                    data = json.load(f)
                break
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                data = {}
                break
        else:
            return None
        entry = self._entry(filename, time.time())
        from changedetectionio.notification.masking import mask_notification_url
        urls = data.get('notification_urls') or []
        item = {key: value for key, value in entry.items() if key != 'filename'}
        item.update({
            'state': {QUEUE_DIR: 'queued', FAIL_DIR: 'failed', SENT_DIR: 'sent'}[which],
            'title': data.get('notification_title'),
            'body': data.get('notification_body'),
            'format': data.get('notification_format'),
            # The style it was made in ('htmlcolor' ...), where "System default" has been looked up
            'style': data.get('notification_style_used') or data.get('notification_format'),
            # False for one that could not be made when it was queued: its title and body are still a template
            'tokens_rendered': bool(data.get('tokens_rendered')),
            # From a "Send test notification" button
            'is_test': bool(data.get('is_test')),
            'watch_url': data.get('watch_url'),
            # The check that made it: every notification of that one check has the same
            'job_id': data.get('job_id'),
            'url_masked': mask_notification_url(urls[0]) if urls else None,
            'attempts_log': data.get('attempts_log') or [],
            'has_screenshot': bool(self._screenshot_path(which, FILENAME_RE.match(filename))),
            # Where it is kept, for whoever wants to look at the file itself
            'path': os.path.join(self._dir(which), filename),
            'edited': bool(data.get('edits_log')),
            'sending': FILENAME_RE.match(filename).group('state') == 's',
        })
        return item

    def retry(self, item_id):
        which, filename = self._find(item_id, dirs=(FAIL_DIR,))
        if not filename:
            return False
        new_name = f"{item_id}.a0.t{int(time.time())}.json"
        if not self._move(FAIL_DIR, filename, QUEUE_DIR, new_name):
            return False
        self._recount_failed()
        parsed = FILENAME_RE.match(new_name)
        self.notification_q.put({'spool_file': new_name, 'uuid': None if parsed.group('watch') == 'none' else parsed.group('watch')})
        return True

    def send_now(self, item_id):
        which, filename = self._find(item_id, dirs=(QUEUE_DIR,))
        if not filename or FILENAME_RE.match(filename).group('state') != 't':
            return False
        parsed = FILENAME_RE.match(filename)
        with self._lock:
            self._released.append({'spool_file': filename, 'uuid': None if parsed.group('watch') == 'none' else parsed.group('watch')})
        return True

    def pop_released(self):
        with self._lock:
            return self._released.pop(0) if self._released else None

    def can_edit(self, item):
        if not item:
            return False
        # What failed, and what waits (for its turn, or for another attempt) - not what a runner is sending
        return item.get('state') == STATE_FAILED or (item.get('state') == STATE_QUEUED and not item.get('sending'))

    def update_item(self, item_id, title=None, body=None):
        which, filename = self._find(item_id, dirs=(FAIL_DIR, QUEUE_DIR))
        if not filename:
            return False
        parsed = FILENAME_RE.match(filename)
        path = os.path.join(self._dir(which), filename)
        held = None
        if which == QUEUE_DIR:
            if parsed.group('state') != 't':
                # A runner has it (.s): it is on its way out
                return False
            # Taken out of the runners' reach while it is changed, the way a runner takes it: only one can
            held = os.path.join(self._dir(QUEUE_DIR), f"{parsed.group('id')}.a{parsed.group('attempts')}.s{int(time.time())}.json")
            try:
                _patiently(os.rename, path, held)
            except OSError:
                return False
        changed = False
        try:
            with open(held or path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if title is not None:
                data['notification_title'] = title
            if body is not None:
                data['notification_body'] = body
                if 'PLACEMARKER' not in body:
                    # Plain text now: nothing for the sender to colour
                    data['sender_takes_diff_markers'] = False
            data.setdefault('edits_log', []).append({'at': int(time.time())})
            _write_json(held or path, data)
            changed = True
        except (OSError, ValueError) as e:
            logger.error(f"Notification {item_id} could not be changed: {e}")
        finally:
            if held:
                # Back under the name it had, and back in line: a runner that came for it meanwhile found
                # nothing and let it go
                try:
                    _patiently(os.rename, held, path)
                    if int(parsed.group('t')) <= time.time():
                        self.notification_q.put({'spool_file': filename, 'uuid': None if parsed.group('watch') == 'none' else parsed.group('watch')})
                    else:
                        with self._lock:
                            heapq.heappush(self._waiting, (int(parsed.group('t')), filename))
                except OSError as e:
                    logger.error(f"Queued notification {item_id} could not be put back after it was changed: {e}")
        return changed

    def peek(self, item_id):
        which, filename = self._find(item_id)
        if not filename:
            return None
        try:
            with open(os.path.join(self._dir(which), filename), 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        from changedetectionio.notification_service import FormattableTimestamp, NotificationContextData
        for key in ('attempts_log', 'edits_log', 'engine', 'screenshot_file', 'screenshot_name'):  # (not what a send needs)
            data.pop(key, None)
        change_timestamp = data.pop('change_timestamp', None)
        n_object = NotificationContextData(data)
        if change_timestamp:
            n_object['change_datetime'] = FormattableTimestamp(change_timestamp)
        return n_object

    def replay(self, item_id):
        which, filename = self._find(item_id, dirs=(FAIL_DIR, SENT_DIR))
        if which == FAIL_DIR:
            return self.retry(item_id)
        if not filename:
            return False
        # One that was sent stays as it is, what goes out is a new notification made from it
        parsed = FILENAME_RE.match(filename)
        try:
            with open(os.path.join(self._dir(SENT_DIR), filename), 'r', encoding='utf-8') as f:
                data = json.load(f)
            urls = data.pop('notification_urls', None) or []
            for key in ('attempts_log', 'engine', 'screenshot_file'):
                data.pop(key, None)
            screenshot = self._screenshot_path(SENT_DIR, parsed)
            watch_uuid = None if parsed.group('watch') == 'none' else parsed.group('watch')
            new_name = self._write_notification(data, urls[0], int(parsed.group('index')), parsed.group('type'), watch_uuid,
                                                int(time.time()), screenshot, data.pop('screenshot_name', None), None)
        except (OSError, ValueError, IndexError) as e:
            logger.error(f"Notification {item_id} could not be queued again: {e}")
            return False
        self.notification_q.put({'spool_file': new_name, 'uuid': watch_uuid})
        return True

    def delete(self, item_id):
        which, filename = self._find(item_id)
        if not filename:
            return False
        if which == QUEUE_DIR:
            parsed = FILENAME_RE.match(filename)
            if parsed.group('state') != 't':
                # A runner is sending it at this moment
                return False
            # Taken the way a runner takes it, so that it cannot go out while it is being thrown away
            held = f"{parsed.group('id')}.a{parsed.group('attempts')}.s{int(time.time())}.json"
            try:
                _patiently(os.rename, os.path.join(self._dir(QUEUE_DIR), filename), os.path.join(self._dir(QUEUE_DIR), held))
            except OSError:
                return False
            if not self._remove_item(QUEUE_DIR, held):
                # Could not be removed: back under its name and back in line, as it was. Left as "being sent"
                # it would go out at the next start.
                logger.error(f"Queued notification {item_id} could not be deleted")
                try:
                    _patiently(os.rename, os.path.join(self._dir(QUEUE_DIR), held), os.path.join(self._dir(QUEUE_DIR), filename))
                    with self._lock:
                        heapq.heappush(self._waiting, (int(parsed.group('t')), filename))
                except OSError as e:
                    logger.error(f"Queued notification {item_id} could not be put back after it could not be deleted: {e}")
                return False
            return True
        removed = self._remove_item(which, filename)
        self._recount_failed()
        return removed

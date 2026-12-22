"""
How a notification gets from "a change was found" to "sent": the notification queue handler.

    NotificationQueueHandler   the base class (ABC) below, what the rest of the application talks to
    FileQueued.py              the default: every notification is a file in <datastore>/notifications/ until it
                               is sent, failed ones are retried and then kept in fail/ to be looked at
    Minimum.py                 NOTIFICATION_QUEUE_HANDLER=minimum - straight onto the in-memory queue and sent, as
                               it always was. Nothing is written, nothing is retried, the lists are always empty.

Which one is used is decided once at startup by the NOTIFICATION_QUEUE_HANDLER environment variable
('file', the default, or 'minimum'). 'minimum' is there so that anyone who hits a problem with the file queue can
go back to the plain behaviour straight away.

The application only ever does four things with a handler:

    handler.put(n_object)            a notification to send (notification_service.py)
    handler.load(item)               what came off the in-memory queue -> the notification to send (the runner)
    handler.sent(item) / .failed()   how that went (the runner)
    handler.query(NotificationQuery) the list for the page at /settings/notifications/queue and the API

The list is asked for through one method, query(): which states, which service, which watch, from where and how
many. That is all a handler has to answer, however it keeps its notifications - the file queue reads directory
listings, one that kept them in a database would turn the same NotificationQuery into a SELECT with a WHERE,
ORDER BY, LIMIT and OFFSET. Paging, filters and counts are therefore the same everywhere above the handler.
"""
import os
import threading
from abc import ABC, abstractmethod
from typing import NamedTuple, Optional

from blinker import signal
from loguru import logger

HANDLER_ENV_VAR = 'NOTIFICATION_QUEUE_HANDLER'
HANDLER_FILE = 'file'
HANDLER_MINIMUM = 'minimum'
HANDLER_DEFAULT = HANDLER_FILE


# What a watch says while a notification of it could not be sent, a link to the activity page
WATCH_ERROR_TEXT = "Notification error detected, see the notification activity."

STATE_QUEUED = 'queued'
STATE_FAILED = 'failed'
STATE_SENT = 'sent'
STATES = (STATE_QUEUED, STATE_FAILED, STATE_SENT)


class NotificationQuery(NamedTuple):
    """What to list. Everything is optional: the default is the newest 50 of everything."""
    # Any of STATES, empty for all of them
    states: tuple = ()
    # The service, as in a notification URL's scheme ("discord")
    type: Optional[str] = None
    watch_uuid: Optional[str] = None
    offset: int = 0
    # None for no limit
    limit: Optional[int] = 50
    # Each item of the page also gets its 'attempts_log' ([{'at', 'ok', 'error', 'log'}]): every try that was made, for
    # a list that shows them. Costs a handler more than the list alone (the file queue opens those files).
    with_attempts: bool = False


class NotificationPage(NamedTuple):
    """One page of the list, newest first, and what is needed to draw the filters and the pager around it."""
    # Each: {'id', 'state', 'when' (its latest event: queued, failed or sent at), 'age', 'queued_at', 'state_at',
    #        'type', 'index', 'watch_uuid', 'attempts', 'sending'} - only what is safe to show anywhere
    items: list
    # How many match the query in all, not only on this page
    total: int
    # {state: how many there are}, whatever the query's own states (the numbers on the status filter)
    state_counts: dict
    # The services there are notifications of, for the service filter
    types: list


class NotificationHardFail(Exception):
    """Raised while sending for something that trying again cannot fix (where it goes is not allowed, it needs
    something this installation does not have). The notification goes straight to the failed list.
    user_message: what to change, for whoever looks at it there."""

    def __init__(self, message, user_message=None):
        super().__init__(message)
        self.user_message = user_message or message


class IANARestrictedHardFail(NotificationHardFail):
    """Sending it meant connecting to a private or reserved (IANA restricted) address, and that is not allowed here.
    Never with the URL or the hostname in it, passwords and tokens are in there."""

    def __init__(self):
        super().__init__(
            "The notification's address is a private or reserved one, and neither "
            "ALLOW_NOTIFICATION_DESTINATION_IANA_PRIVATE nor ALLOW_IANA_RESTRICTED_ADDRESSES is set",
            user_message="This notification goes to a private or reserved address, so it was not sent. "
                         "To allow that for notifications set the environment variable "
                         "ALLOW_NOTIFICATION_DESTINATION_IANA_PRIVATE=true, or add only its hostname or address to "
                         "ALLOW_IANA_PRIVATE_HOSTS, and restart, then send it again. "
                         "(ALLOW_IANA_RESTRICTED_ADDRESSES=true allows it for everything, watches included.)")


class NotificationQueueHandler(ABC):
    # Shown in the UI / API, and what NOTIFICATION_QUEUE_HANDLER is set to for it
    name = None
    # False for a handler that keeps nothing: the lists are empty and list_message() says why
    keeps_lists = True

    def __init__(self, datastore, notification_q):
        self.datastore = datastore
        self.notification_q = notification_q

    # ---- Sending ---------------------------------------------------------------------------------------------

    @abstractmethod
    def put(self, n_object):
        """Take a notification (NotificationContextData) for sending."""

    @abstractmethod
    def load(self, item):
        """`item` is what came off the in-memory queue. Returns the NotificationContextData to send, or None
        when there is nothing to send any more (it was deleted while it waited)."""

    def sent(self, item, sent_objs=None):
        """The notification of `item` was sent."""

    def failed(self, item, error):
        """Sending the notification of `item` raised `error`."""

    def requeue_due(self):
        """Called by the runner about once a second while it has nothing to do: put whatever is due for another
        attempt back on the in-memory queue."""

    def start(self):
        """Once, at startup, before the runner threads: pick up what was left from the last run."""

    # ---- The list -------------------------------------------------------------------------------------------

    def query(self, query: NotificationQuery) -> NotificationPage:
        """The one method a handler answers the list with, see NotificationQuery / NotificationPage."""
        return NotificationPage(items=[], total=0, state_counts={state: 0 for state in STATES}, types=[])

    def has_failure(self, watch_uuid, since=0):
        """Whether a notification of this watch failed and is not delivered: it waits for another attempt, or it
        was given up on after `since`. None for a handler that keeps no lists, it cannot know."""
        if not self.keeps_lists:
            return None
        found = self.query(NotificationQuery(states=(STATE_QUEUED, STATE_FAILED), watch_uuid=watch_uuid, limit=None)).items
        return any(item['attempts'] > 0 if item['state'] == STATE_QUEUED else item['state_at'] >= since for item in found)

    # The API's lists, from query(): everything of one state
    def list_queued(self):
        """Waiting to be sent or for another attempt, oldest first"""
        return sorted(self.query(NotificationQuery(states=(STATE_QUEUED,), limit=None)).items, key=lambda item: (item['queued_at'], item['id']))

    def list_failed(self):
        return self.query(NotificationQuery(states=(STATE_FAILED,), limit=None)).items

    def list_sent(self):
        return self.query(NotificationQuery(states=(STATE_SENT,), limit=None)).items

    def queued_count(self):
        """How many are waiting to be sent or for another attempt: the number on the "Activity" tab."""
        return self.query(NotificationQuery(states=(STATE_QUEUED,), limit=1)).state_counts.get(STATE_QUEUED, 0)

    def failed_total(self):
        """How many are in the failed list in all: the number on the "Failed" tab."""
        return self.query(NotificationQuery(states=(STATE_FAILED,), limit=1)).state_counts.get(STATE_FAILED, 0)

    def retry_policy(self):
        """How a failed send is tried again and how long one that gave up is kept, for the text at the top of the
        failed list: {'delays': [seconds before attempt 2, 3, ...], 'keep_days': int}. None for a handler that
        does neither."""
        return None

    def failed_count(self):
        """How many failed since the list was last looked at (acknowledge_failed()), cheap enough to ask on every
        page: the red count on the menu."""
        return 0

    def acknowledge_failed(self):
        """The failed ones have been seen: failed_count() starts from nothing again. They stay in the list."""

    def get_item(self, item_id):
        """Everything about one notification for its detail page, None when there is no such thing:
        {'id', 'state' ('queued'|'failed'|'sent'), ...the list fields..., 'title', 'body', 'format',
         'url_masked', 'attempts_log': [{'at', 'ok', 'error', 'log'}]}"""
        return None

    def retry(self, item_id):
        """A failed notification goes back to be sent again. True when it was there."""
        return False

    def delete(self, item_id):
        """A notification is thrown away, whatever became of it - but not one that is being sent at this moment.
        True when it was there."""
        return False

    # ---- Holding everything back, and changing what waits ------------------------------------------------
    # False for a handler that cannot hold notifications back (it keeps nothing to hold)
    can_pause = False

    # The application setting that says all sending is paused (settings > application)
    PAUSED_SETTING = 'notifications_paused'

    def is_paused(self):
        """True while nothing is to be sent: notifications are still taken and wait. Asked by the runner before
        every send, a dictionary lookup. The setting does nothing for a handler that cannot hold anything back,
        which then could never be let go again either."""
        return bool(self.can_pause and self.datastore.data['settings']['application'].get(self.PAUSED_SETTING))

    def set_paused(self, paused):
        """Hold all sending back, or let it go again. An application setting, so it survives a restart."""
        if not self.can_pause:
            return
        self.datastore.data['settings']['application'][self.PAUSED_SETTING] = bool(paused)
        self.datastore.commit()
        logger.info(f"Notification sending {'paused' if paused else 'resumed'}")

    def send_now(self, item_id):
        """While sending is paused: let this one waiting notification out all the same. True when it was there."""
        return False

    def pop_released(self):
        """Asked by the runner while sending is paused: the next notification send_now() let out (what would
        have come off the in-memory queue for it), None when there is none."""
        return None

    def can_edit(self, item):
        """Whether this notification (as get_item() gives it) can be changed with update_item() right now."""
        return False

    def update_item(self, item_id, title=None, body=None):
        """Change the title and body of a notification before it is sent (again): a failed one at any time - to
        fix what the other end did not like and send it again - and a waiting one only while sending is paused,
        so that it cannot go out in the middle of being changed. True when it was changed."""
        return False

    def peek(self, item_id):
        """The notification as it would be sent (NotificationContextData), without sending or claiming it. None
        when there is no such thing. For showing what goes out, see the activity page's "What is sent"."""
        return None

    def replay(self, item_id):
        """Send a notification again: a failed one is retried, one that was sent is queued once more as a new
        notification (the sent one stays where it is). True when it was there."""
        return self.retry(item_id)

    def list_message(self):
        """Text for the top of the lists, None for nothing. A handler that keeps no lists says so here."""
        return None


_handler = None
# Recording how a send went and what the watch says about it go together: with several runners, one that was sent
# could otherwise take away the error that another one is just setting
_result_lock = threading.Lock()


def record_result(handler, datastore, item, watch_uuid, sent_objs=None, error=None):
    """The runner sent the notification of `item`, or that raised `error`: tell the handler, and set or clear the
    error shown on the watch. Every notification URL is a notification of its own, so the error is only cleared
    when nothing else of the watch is still failing."""
    with _result_lock:
        recorded = False
        if handler:
            try:
                if error is None:
                    handler.sent(item, sent_objs)
                else:
                    handler.failed(item, error)
                recorded = True
            except Exception as e:
                logger.error(f"Recording the result of a notification: {e}")

        # No watch for a 'test' from the global settings, or it was deleted meanwhile
        watch = datastore.data['watching'].get(watch_uuid) if watch_uuid else None
        if not watch:
            return
        if error is not None:
            text = WATCH_ERROR_TEXT
        elif recorded and watch.get('last_notification_error') \
                and handler.has_failure(watch_uuid, since=watch.get('last_checked') or 0) is False:
            # (a check clears the error too, what was given up on before the last one is not what it is about)
            text = False
        else:
            return
        datastore.update_watch(uuid=watch_uuid, update_obj={'last_notification_error': text})

    # The watch list shows it straight away
    signal('watch_check_update').send(watch_uuid=watch_uuid)


def handler_name_from_env():
    name = (os.getenv(HANDLER_ENV_VAR) or HANDLER_DEFAULT).strip().lower()
    if name not in (HANDLER_FILE, HANDLER_MINIMUM):
        logger.warning(f"{HANDLER_ENV_VAR}={name!r} is not one of '{HANDLER_FILE}', '{HANDLER_MINIMUM}', using '{HANDLER_DEFAULT}'")
        return HANDLER_DEFAULT
    return name


def create_handler(datastore, notification_q, name=None):
    """A new handler (not the application's own, see init_handler())."""
    name = name or handler_name_from_env()
    if name == HANDLER_MINIMUM:
        from .Minimum import MinimumNotificationQueueHandler
        return MinimumNotificationQueueHandler(datastore, notification_q)
    from .FileQueued import FileQueuedNotificationQueueHandler
    return FileQueuedNotificationQueueHandler(datastore, notification_q)


def init_handler(datastore, notification_q):
    """Create the application's handler. Called once when the application starts."""
    global _handler
    _handler = create_handler(datastore, notification_q)
    logger.info(f"Notification queue handler: '{_handler.name}'")
    return _handler


def get_handler():
    """The application's handler, None before the application has started (some tests, the RSS feeds)."""
    return _handler


def handler_for(notification_q):
    """The handler that feeds this in-memory queue: the application's own when it is the application's queue.
    None for any other queue (a test's own), which then gets the notification put on it directly."""
    if _handler is not None and _handler.notification_q is notification_q:
        return _handler
    return None

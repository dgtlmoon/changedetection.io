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
    handler.list_queued() ...        the lists for the pages under /settings/notifications/queue and the API
"""
import os
from abc import ABC, abstractmethod

from loguru import logger

HANDLER_ENV_VAR = 'NOTIFICATION_QUEUE_HANDLER'
HANDLER_FILE = 'file'
HANDLER_MINIMUM = 'minimum'
HANDLER_DEFAULT = HANDLER_FILE


class NotificationHardFail(Exception):
    """Raised while sending for something that trying again cannot fix (where it goes is not allowed, it needs
    something this installation does not have). The notification goes straight to the failed list.
    user_message: what to change, for whoever looks at it there."""

    def __init__(self, message, user_message=None):
        super().__init__(message)
        self.user_message = user_message or message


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

    # ---- The lists ------------------------------------------------------------------------------------------
    # Each a list of dicts with only what is safe to show anywhere (never a notification URL):
    #   {'id', 'age' (seconds since it was queued), 'queued_at', 'state_at', 'type' (the service, "discord"),
    #    'index' (which of the notification URLs in its list, 1-based), 'watch_uuid', 'attempts',
    #    'sending' (a runner is sending it right now)}

    def list_queued(self):
        return []

    def list_failed(self):
        return []

    def list_sent(self):
        return []

    def failed_count(self):
        """How many are in the failed list, cheap enough to ask on every page (the menu's badge)."""
        return 0

    def get_item(self, item_id):
        """Everything about one notification for its detail page, None when there is no such thing:
        {'id', 'state' ('queued'|'failed'|'sent'), ...the list fields..., 'title', 'body', 'format',
         'url_masked', 'attempts_log': [{'at', 'ok', 'error'}]}"""
        return None

    def retry(self, item_id):
        """A failed notification goes back to be sent again. True when it was there."""
        return False

    def delete(self, item_id):
        """A failed notification is thrown away. True when it was there."""
        return False

    def list_message(self):
        """Text for the top of the lists, None for nothing. A handler that keeps no lists says so here."""
        return None


_handler = None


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

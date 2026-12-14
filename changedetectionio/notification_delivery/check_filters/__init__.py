"""Checks every notification has to pass before it is handed to its service.

Each check is a file in this directory with a NotificationCheckFilter in it. They are all found and run, in the
order of their file names, on the finished notification of each notification URL: where it goes, and the title and
body exactly as that service would be given them. A check that does not like what it sees raises
NotificationHardFail, with what the user should do about it: the notification is not sent and not retried, it is
kept in the failed list with that message, to be looked at, edited and sent again.

They run in two places, the same filters both times (run_check_filters()):

    when a notification is queued   so that it is refused there and then (notification_delivery/FileQueued.py)
    right before it is sent         whatever way it got there: edited by hand since, replayed, a file from an
                                    older version, or sent without the queue (notification/handler.py)

Adding a check is adding a file here, nothing else has to know about it. placemarkers_not_present.py is the first
one; refusing addresses a notification must never go to is meant to be the next.
"""
import importlib
import pkgutil
from abc import ABC, abstractmethod
from typing import NamedTuple, Optional

from loguru import logger

from .. import NotificationHardFail  # noqa: F401 (what a filter raises, here for the filters to import)


class NotificationToCheck(NamedTuple):
    """One notification to one notification URL, finished."""
    # The notification URL it goes to, with its tokens filled in
    url: str
    title: str
    body: str
    # The service's sender is given the diff's internal markers on purpose and turns them into its own colours
    sender_takes_diff_markers: bool = False
    watch_uuid: Optional[str] = None


class NotificationCheckFilter(ABC):
    @abstractmethod
    def check(self, notification: NotificationToCheck, datastore):
        """Returns nothing when the notification may be sent. Raises NotificationHardFail(message,
        user_message=...) when it may not."""


_filters = None


def load_filters():
    """One of each NotificationCheckFilter found in this directory, in the order of their file names."""
    global _filters
    if _filters is None:
        found = []
        for module_info in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
            module = importlib.import_module(f"{__name__}.{module_info.name}")
            for candidate in vars(module).values():
                if (isinstance(candidate, type) and issubclass(candidate, NotificationCheckFilter)
                        and candidate is not NotificationCheckFilter and candidate.__module__ == module.__name__):
                    found.append(candidate())
        _filters = found
        logger.debug(f"Notification check filters: {', '.join(type(f).__name__ for f in found) or 'none'}")
    return _filters


def run_check_filters(notification: NotificationToCheck, datastore):
    """Every filter, in order. The first NotificationHardFail is what comes out."""
    for check_filter in load_filters():
        check_filter.check(notification, datastore)

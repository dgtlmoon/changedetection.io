"""The diff's internal markers never reach anybody.

While a notification is made, what was added, removed and changed is marked in its text with markers such as
@changed_PLACEMARKER_OPEN ... @changed_PLACEMARKER_CLOSED. Preparing the notification for its service turns them
into what that service shows (coloured HTML, bold and strike-through, "(changed)"). One that still has them when it
is about to go out was not prepared properly, and would arrive as that gibberish: it is refused instead.
"""
from changedetectionio.diff import (ADDED_PLACEMARKER_CLOSED, ADDED_PLACEMARKER_OPEN, CHANGED_INTO_PLACEMARKER_CLOSED,
                                    CHANGED_INTO_PLACEMARKER_OPEN, CHANGED_PLACEMARKER_CLOSED, CHANGED_PLACEMARKER_OPEN,
                                    REMOVED_PLACEMARKER_CLOSED, REMOVED_PLACEMARKER_OPEN)

from . import NotificationCheckFilter, NotificationHardFail, NotificationToCheck

MARKERS = (ADDED_PLACEMARKER_OPEN, ADDED_PLACEMARKER_CLOSED, REMOVED_PLACEMARKER_OPEN, REMOVED_PLACEMARKER_CLOSED,
           CHANGED_PLACEMARKER_OPEN, CHANGED_PLACEMARKER_CLOSED, CHANGED_INTO_PLACEMARKER_OPEN,
           CHANGED_INTO_PLACEMARKER_CLOSED)


class PlacemarkersNotPresent(NotificationCheckFilter):
    def check(self, notification: NotificationToCheck, datastore):
        # A title is plain text for every service. The body too, but for the service whose sender is given the
        # markers and colours the changes itself.
        places = [('title', notification.title)]
        if not notification.sender_takes_diff_markers:
            places.append(('body', notification.body))
        for where, text in places:
            found = next((marker for marker in MARKERS if marker in (text or '')), None)
            if found:
                raise NotificationHardFail(
                    f"The notification's {where} still has the diff's internal marker {found} in it",
                    user_message=f"The {where} of this notification still has internal markers in it ({found} ...) "
                                 f"where the changes should be shown, so it was not sent. Edit it to take them out "
                                 f"and send it again. It should never have been made like this, please report it.")

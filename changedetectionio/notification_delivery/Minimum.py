"""NOTIFICATION_QUEUE_HANDLER=minimum: a notification goes straight onto the in-memory queue and is sent once.

Exactly what the application did before there was a file queue. Nothing is written to disk, a notification that
fails is not tried again, and one that is waiting when the application stops is gone. The queued / failed / sent
lists are always empty.
"""
from flask_babel import gettext

from . import HANDLER_ENV_VAR, HANDLER_MINIMUM, NotificationQueueHandler


class MinimumNotificationQueueHandler(NotificationQueueHandler):
    name = HANDLER_MINIMUM
    keeps_lists = False

    def put(self, n_object):
        return self.notification_q.put(n_object)

    def load(self, item):
        return item

    def list_message(self):
        return gettext("The '%(name)s' notification queue handler sends each notification straight away and keeps no lists: nothing is shown here, and a notification that fails is not tried again. Remove %(env)s=%(name)s to use the file queue.",
                       name=self.name, env=HANDLER_ENV_VAR)

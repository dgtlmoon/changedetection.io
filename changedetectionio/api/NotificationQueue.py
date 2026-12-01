from flask_restful import Resource

from . import auth, validate_openapi_request


def _safe(entries):
    """What is fit for a monitoring tool: when, which service, which watch. Never a notification URL or body."""
    return [{key: entry.get(key) for key in ('id', 'age', 'queued_at', 'state_at', 'type', 'index', 'watch_uuid', 'attempts', 'sending')}
            for entry in entries]


class _NotificationList(Resource):
    def __init__(self, **kwargs):
        # datastore is a black box dependency
        self.datastore = kwargs['datastore']

    @staticmethod
    def _handler():
        from changedetectionio import notification_delivery
        return notification_delivery.get_handler()


class NotificationQueueList(_NotificationList):
    @auth.check_token
    @validate_openapi_request('listQueuedNotifications')
    def get(self):
        """Notifications waiting to be sent, or for their next attempt."""
        handler = self._handler()
        return _safe(handler.list_queued() if handler else []), 200


class NotificationFailedList(_NotificationList):
    @auth.check_token
    @validate_openapi_request('listFailedNotifications')
    def get(self):
        """Notifications that could not be sent after every attempt."""
        handler = self._handler()
        return _safe(handler.list_failed() if handler else []), 200

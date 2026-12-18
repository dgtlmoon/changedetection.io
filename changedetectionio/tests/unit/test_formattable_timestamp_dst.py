#!/usr/bin/env python3

# run from dir above changedetectionio/ dir
# python3 -m unittest changedetectionio.tests.unit.test_formattable_timestamp_dst

import datetime
import os
import time
import unittest

from changedetectionio.notification_service import FormattableTimestamp


@unittest.skipUnless(hasattr(time, 'tzset'), 'needs time.tzset()')
class TestFormattableTimestampDaylightSaving(unittest.TestCase):
    """{{ change_datetime }} is written in the local time that applied at the time of the change,
    not in the offset that is in force when the notification is rendered."""

    def setUp(self):
        self._old_tz = os.environ.get('TZ')
        os.environ['TZ'] = 'Europe/Berlin'
        time.tzset()

    def tearDown(self):
        if self._old_tz is None:
            os.environ.pop('TZ', None)
        else:
            os.environ['TZ'] = self._old_tz
        time.tzset()

    def _ts(self, *args):
        return int(datetime.datetime(*args, tzinfo=datetime.timezone.utc).timestamp())

    def test_summer_timestamp_rendered_in_winter(self):
        # 2026-07-01 10:00 UTC is 12:00 CEST (UTC+2) in Berlin, whatever the date is now
        token = FormattableTimestamp(self._ts(2026, 7, 1, 10, 0))
        self.assertEqual(str(token), '2026-07-01 12:00:00 CEST')
        self.assertEqual(token(format='%H:%M %z'), '12:00 +0200')

    def test_winter_timestamp_rendered_in_summer(self):
        # 2026-12-18 10:00 UTC is 11:00 CET (UTC+1)
        token = FormattableTimestamp(self._ts(2026, 12, 18, 10, 0))
        self.assertEqual(str(token), '2026-12-18 11:00:00 CET')
        self.assertEqual(token(format='%H:%M %z'), '11:00 +0100')

    def test_either_side_of_the_clocks_going_forward(self):
        # Europe/Berlin clocks went forward at 2026-03-29 01:00 UTC
        before = FormattableTimestamp(self._ts(2026, 3, 29, 0, 59))
        after = FormattableTimestamp(self._ts(2026, 3, 29, 1, 0))
        self.assertEqual(str(before), '2026-03-29 01:59:00 CET')
        self.assertEqual(str(after), '2026-03-29 03:00:00 CEST')


if __name__ == '__main__':
    unittest.main()

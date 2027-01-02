#!/usr/bin/env python3
"""Two saves of the same watch at once: what is on the disk afterwards has to be the newest.

A check that was saving a watch could write its older copy over the one saved meanwhile (its group removed), the
change was then only in memory and gone after a restart."""

import json
import os
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch

from changedetectionio.model import Watch


class TestCommitConcurrent(unittest.TestCase):
    def setUp(self):
        self.path = tempfile.mkdtemp()
        self.datastore = {'settings': {'application': {'tags': {}}}, 'watching': {}}
        self.watch = self._watch({'url': 'http://localhost/', 'uuid': 'aaaa', 'tags': ['removed', 'kept']})
        os.makedirs(self.watch.data_dir, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.path, ignore_errors=True)

    def _watch(self, default):
        return Watch.model(datastore_path=self.path, __datastore=self.datastore, default=default)

    def _tags_on_disk_after_save_during_a_save(self, newer):
        """Save self.watch, and while that has its copy of the data but did not write it yet, save `newer`"""
        real_save = Watch.model._save_to_disk
        first_has_its_copy = threading.Event()
        newer_is_saved = threading.Event()

        def save(obj, data_dict, uuid):
            if not first_has_its_copy.is_set():
                first_has_its_copy.set()
                # Time for the newer one to overtake, which it must not
                newer_is_saved.wait(1)
            real_save(obj, data_dict, uuid)

        def save_newer():
            first_has_its_copy.wait(10)
            newer['tags'] = ['kept']
            newer.commit()
            newer_is_saved.set()

        with patch.object(Watch.model, '_save_to_disk', save):
            threads = [threading.Thread(target=f, daemon=True) for f in (self.watch.commit, save_newer)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(10)
                self.assertFalse(t.is_alive())

        with open(os.path.join(self.watch.data_dir, 'watch.json')) as f:
            return json.load(f)['tags']

    def test_older_save_does_not_replace_the_newer(self):
        self.assertEqual(self._tags_on_disk_after_save_during_a_save(self.watch), ['kept'])

    def test_also_when_the_watch_got_a_new_object(self):
        """As when its processor is changed, the check still has the old object"""
        self.assertEqual(self._tags_on_disk_after_save_during_a_save(self._watch(dict(self.watch))), ['kept'])


if __name__ == '__main__':
    unittest.main()

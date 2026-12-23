#!/usr/bin/env python3

# run from dir above changedetectionio/ dir
# python3 -m unittest changedetectionio.tests.unit.test_processor_name_history_path

"""GHSA-hpjf-fmwg-9rwq - the history index filename is built from the watch's processor name.

A watch.json from a restored backup (or edited on disk) could carry a processor name with a path in
it, 'history-{processor}.txt' then pointed outside of the watch's directory.
"""

import os
import shutil
import tempfile
import unittest

from changedetectionio.model import Watch
from changedetectionio.processors import is_plain_processor_name

NOT_PLAIN = (
    '../../../../tmp/pwned',
    '../pwned',
    '..',
    '.',
    '/etc/cron.d/pwned',
    'subdir/pwned',
    '..\\..\\pwned',
    'text_json_diff.json',
    'text_json_diff\n',
    'text json diff',
    'text_json_diff\x00',
    '',
    None,
    5,
    ['text_json_diff'],
    {'text_json_diff': 1},
)


class TestPlainProcessorName(unittest.TestCase):

    def test_plain_names(self):
        for name in ('text_json_diff', 'restock_diff', 'image_ssim_diff', 'some-plugin_processor2', 'X'):
            with self.subTest(name=name):
                self.assertTrue(is_plain_processor_name(name))

    def test_names_that_are_not_plain(self):
        for name in NOT_PLAIN:
            with self.subTest(name=name):
                self.assertFalse(is_plain_processor_name(name))


class TestHistoryIndexFilename(unittest.TestCase):

    def setUp(self):
        self.datastore_path = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.datastore_path, ignore_errors=True)
        self.mock_datastore = {'settings': {'application': {}}, 'watching': {}}

    def _watch(self, processor):
        watch = Watch.model(datastore_path=self.datastore_path, __datastore=self.mock_datastore, default={})
        # Straight into the dict, as if every check before here had been skipped
        watch['processor'] = processor
        return watch

    def test_default_and_other_processors(self):
        self.assertEqual(self._watch('text_json_diff').history_index_filename, 'history.txt')
        self.assertEqual(self._watch(None).history_index_filename, 'history.txt')
        self.assertEqual(self._watch('').history_index_filename, 'history.txt')
        self.assertEqual(self._watch('restock_diff').history_index_filename, 'history-restock_diff.txt')
        # Not installed, still a plain name
        self.assertEqual(self._watch('some-plugin_processor2').history_index_filename, 'history-some-plugin_processor2.txt')

    def test_never_a_path(self):
        for name in NOT_PLAIN:
            with self.subTest(name=name):
                filename = self._watch(name).history_index_filename
                self.assertEqual(filename, 'history.txt')

    def test_history_stays_in_the_watch_directory(self):
        outside_dir = os.path.join(self.datastore_path, 'outside')
        os.makedirs(outside_dir)
        outside_index = os.path.join(outside_dir, 'idx.txt')
        with open(outside_index, 'w') as f:
            f.write("1700000000,planted.txt\n")

        watch = self._watch('../../../outside/idx')
        watch.ensure_data_dir_exists()
        # What makes 'history-../..' resolve, a restored backup can bring this directory along
        os.makedirs(os.path.join(watch.data_dir, 'history-..'))
        with open(os.path.join(watch.data_dir, 'planted.txt'), 'w') as f:
            f.write("planted")

        self.assertFalse(watch.has_history)
        self.assertEqual(dict(watch.history), {})

        watch.save_history_blob(contents="hello", timestamp=1700000100, snapshot_id="a")
        watch.save_history_blob(contents="hello again", timestamp=1700000101, snapshot_id="b")
        watch.history_trim(newest_n_items=1)

        self.assertEqual(list(watch.history.keys()), ['1700000101'])
        self.assertTrue(os.path.isfile(os.path.join(watch.data_dir, 'history.txt')))
        with open(outside_index) as f:
            self.assertEqual(f.read(), "1700000000,planted.txt\n")
        self.assertEqual(os.listdir(outside_dir), ['idx.txt'])


if __name__ == '__main__':
    unittest.main()

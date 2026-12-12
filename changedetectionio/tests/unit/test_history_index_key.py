#!/usr/bin/env python3

# run from dir above changedetectionio/ dir
# python3 -m unittest changedetectionio.tests.unit.test_history_index_key

import os
import shutil
import tempfile
import unittest
import uuid as uuid_builder

import brotli

from changedetectionio.model import Watch

MARKER = 'OUTSIDE_WATCH_DIR_MARKER'


class _WatchInTmpDatastore(unittest.TestCase):

    def setUp(self):
        self.datastore_path = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.datastore_path, ignore_errors=True)
        mock_datastore = {'settings': {'application': {}}, 'watching': {}}
        self.watch = Watch.model(datastore_path=self.datastore_path, __datastore=mock_datastore, default={})
        self.watch.ensure_data_dir_exists()

    def _write_index(self, lines):
        """Raw lines straight into the history index, as a restored backup would have them."""
        with open(os.path.join(self.watch.data_dir, self.watch.history_index_filename), 'w', encoding='utf-8') as f:
            f.writelines(lines)

    def _snapshot(self, name='snapshot.txt'):
        with open(os.path.join(self.watch.data_dir, name), 'w') as f:
            f.write('hello')
        return name

    def _outside(self, name, contents=None):
        """A file next to the watch directory (so ../name from inside it)."""
        path = os.path.join(self.datastore_path, name)
        with open(path, 'wb') as f:
            f.write(brotli.compress(MARKER.encode()) if contents is None else contents)
        return path


class TestHistoryIndexKey(_WatchInTmpDatastore):
    """GHSA-7437-6jgc-3r98: the left side of an index line is used in filenames, it must be a plain timestamp."""

    def test_keys_the_app_writes_are_accepted(self):
        # int and str timestamps are both passed to save_history_blob()
        self.watch.save_history_blob(contents="one", timestamp=1000000001, snapshot_id=str(uuid_builder.uuid4()))
        self.watch.save_history_blob(contents="two", timestamp='1000000002', snapshot_id=str(uuid_builder.uuid4()))
        self.assertEqual(list(self.watch.history.keys()), ['1000000001', '1000000002'])

    def test_index_rewritten_by_history_trim_is_accepted(self):
        # history_trim() rewrites the index with \r\n line ends
        for ts in (1000000001, 1000000002, 1000000003):
            self.watch.save_history_blob(contents=f"text {ts}", timestamp=ts, snapshot_id=str(uuid_builder.uuid4()))
        self.watch.history_trim(newest_n_items=2)
        self.assertEqual(list(self.watch.history.keys()), ['1000000002', '1000000003'])

    def test_whitespace_around_a_timestamp_is_accepted(self):
        name = self._snapshot()
        self._write_index([f' 1000000001 , {name} \r\n'])
        self.assertEqual(list(self.watch.history.keys()), ['1000000001'])

    def test_keys_that_are_not_a_timestamp_are_skipped(self):
        name = self._snapshot()
        bad_keys = [
            '../outside',
            '../../tmp/outside-snapshot',
            '/etc/passwd',
            '..',
            '.',
            'sub/1000000001',
            'sub\\1000000001',
            'SECRETKEY',
            '',
            '-1000000001',
            '+1000000001',
            '1000000001.5',
            '1e9',
            '0x10',
            '1_000',
            '1000 000',
            '1000000001\x00',
            # str.isdigit() is true for these, int() fails on the first
            '²',
            '١٢٣',
            # int() refuses a very long run of digits
            '1' * 5000,
        ]
        self._write_index([f'{k},{name}\n' for k in bad_keys] + [f'1000000009,{name}\n'])
        self.assertEqual(list(self.watch.history.keys()), ['1000000009'])
        self.assertEqual(self.watch.history_n, 1)
        self.assertEqual(self.watch.newest_history_key, '1000000009')

    def test_bad_key_does_not_break_the_readers_that_sort_by_key(self):
        # A snapshot file each, history_trim() removes the ones it drops
        self._write_index([f"{k},{self._snapshot(f'{n}.txt')}\n" for n, k in enumerate(('1000000001', '1000000002', '1000000003', 'SECRETKEY'))])
        self.assertEqual(len(self.watch.history), 3)
        # Was a ValueError from int(k), which the watch list page turned into a 500
        self.assertEqual(self.watch.last_changed, 1000000003)
        self.watch['last_viewed'] = 1000000002
        self.assertEqual(self.watch.get_from_version_based_on_last_viewed, '1000000002')
        self.watch.history_trim(newest_n_items=2)
        self.assertEqual(list(self.watch.history.keys()), ['1000000002', '1000000003'])

    def test_line_with_more_than_one_comma_is_skipped_not_raised(self):
        name = self._snapshot()
        self._write_index([f'1000000001,{name},extra\n', f'1000000002,{name}\n'])
        self.assertEqual(list(self.watch.history.keys()), ['1000000002'])

    def test_traversal_key_does_not_read_html_outside_the_watch_dir(self):
        name = self._snapshot()
        self._outside('outside.html.br')
        self._write_index([f'../outside,{name}\n'])
        for key in self.watch.history.keys():
            self.assertNotEqual(self.watch.get_fetched_html(key), MARKER)
        self.assertEqual(self.watch.history, {})

    def test_traversal_key_does_not_delete_html_outside_the_watch_dir(self):
        name = self._snapshot()
        victim = self._outside('victim.html.br')
        # Pruning keeps the newest two, so the oldest line is the one whose file gets removed
        self._write_index([f'../victim,{name}\n', f'1000000002,{name}\n', f'1000000003,{name}\n'])
        self.watch._prune_last_fetched_html_snapshots()
        self.assertTrue(os.path.isfile(victim), "Pruning removed a file outside the watch directory")
        # save_last_fetched_html() prunes too
        self.watch.save_last_fetched_html(timestamp=1000000003, contents='<html></html>')
        self.assertTrue(os.path.isfile(victim), "Pruning removed a file outside the watch directory")


class TestSnapshotNamesStayInWatchDir(_WatchInTmpDatastore):
    """The helpers that build a filename from a timestamp must not leave the watch directory, whatever they get."""

    def test_get_fetched_html_refuses_a_path(self):
        self._outside('outside.html.br')
        self.assertFalse(self.watch.get_fetched_html('../outside'))
        self.assertFalse(self.watch.get_fetched_html(os.path.join(self.datastore_path, 'outside')))

    def test_get_fetched_pdf_refuses_a_path(self):
        self._outside('outside.pdf', contents=b'%PDF-1.4 ' + MARKER.encode())
        self.assertFalse(self.watch.get_fetched_pdf('../outside'))
        self.assertFalse(self.watch.get_fetched_pdf(os.path.join(self.datastore_path, 'outside')))

    def test_get_fetched_html_refuses_a_symlink_that_leaves_the_watch_dir(self):
        outside = self._outside('outside.html.br')
        os.symlink(outside, os.path.join(self.watch.data_dir, '1000000001.html.br'))
        self.assertFalse(self.watch.get_fetched_html(1000000001))

    def test_saved_html_and_pdf_are_still_read_back(self):
        self.watch.save_history_blob(contents="one", timestamp=1000000001, snapshot_id=str(uuid_builder.uuid4()))
        self.watch.save_last_fetched_html(timestamp=1000000001, contents='<html>one</html>')
        self.watch.save_last_fetched_pdf(timestamp=1000000001, contents=b'%PDF-1.4 one')
        # int from the worker, str from the history keys
        self.assertEqual(self.watch.get_fetched_html(1000000001), '<html>one</html>')
        self.assertEqual(self.watch.get_fetched_html('1000000001'), '<html>one</html>')
        self.assertEqual(self.watch.get_fetched_pdf('1000000001'), b'%PDF-1.4 one')

    def test_save_fetched_html_and_pdf_refuse_a_path(self):
        self.watch.save_last_fetched_html(timestamp='../written', contents='<html></html>')
        self.watch.save_last_fetched_pdf(timestamp='../written', contents=b'%PDF-1.4 x')
        self.assertEqual(os.listdir(self.datastore_path), [os.path.basename(self.watch.data_dir)])

    def test_change_summary_refuses_a_version_that_is_a_path(self):
        # from_version / to_version arrive as request arguments on the diff pages
        prompt = 'prompt'
        prompt_hash = self.watch._llm_summary_prompt_hash(prompt)
        # A directory that makes 'change-summary-x/../..' resolvable
        os.mkdir(os.path.join(self.watch.data_dir, 'change-summary-x'))
        with open(os.path.join(self.datastore_path, f'secret-to-2-{prompt_hash}.txt'), 'w') as f:
            f.write(MARKER)

        self.assertEqual(self.watch.get_llm_diff_summary('x/../../secret', '2', prompt=prompt), '')

        self.watch.save_llm_diff_summary('written', 'x/../../planted', '2', prompt=prompt)
        self.assertFalse([f for f in os.listdir(self.datastore_path) if f.startswith('planted')])

    def test_change_summary_still_round_trips(self):
        self.watch.save_llm_diff_summary('Price dropped', '1000000001', '1000000002', prompt='prompt')
        self.assertEqual(self.watch.get_llm_diff_summary('1000000001', '1000000002', prompt='prompt'), 'Price dropped')


class TestClearWatchSkipsDirectories(_WatchInTmpDatastore):

    def test_sub_directory_with_a_dot_in_its_name_does_not_raise(self):
        self.watch.save_history_blob(contents="one", timestamp=1000000001, snapshot_id=str(uuid_builder.uuid4()))
        # A restored backup can bring any sub-directory, was IsADirectoryError from unlink()
        os.mkdir(os.path.join(self.watch.data_dir, 'history-..'))
        os.mkdir(os.path.join(self.watch.data_dir, 'some.dir'))
        self.watch.clear_watch()
        self.assertEqual(self.watch.history, {})
        self.assertFalse(os.path.isfile(os.path.join(self.watch.data_dir, self.watch.history_index_filename)))

    def test_pdf_pruning_skips_a_directory_named_like_a_saved_pdf(self):
        self.watch.save_history_blob(contents="one", timestamp=1000000002, snapshot_id=str(uuid_builder.uuid4()))
        os.mkdir(os.path.join(self.watch.data_dir, '1000000001.pdf'))
        self.watch.save_last_fetched_pdf(timestamp=1000000002, contents=b'%PDF-1.4 one')
        self.assertEqual(self.watch.get_fetched_pdf(1000000002), b'%PDF-1.4 one')


if __name__ == '__main__':
    unittest.main()

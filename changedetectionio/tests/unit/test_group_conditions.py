#!/usr/bin/env python3
"""A group can decide its watches' conditions, the same way it can decide the fetch method, the proxy and the
recheck time: 'off' (the default, the group changes nothing), 'fallback' (only for a watch that has none of its
own) or 'replace' (instead of the watch's own). See model/group_settings.py."""

import shutil
import tempfile
import time
import unittest

from changedetectionio.conditions import execute_ruleset_against_all_plugins
from changedetectionio.model import CONDITIONS_MATCH_LOGIC_DEFAULT
from changedetectionio.model.group_settings import (
    CONDITIONS_GROUP_MODE_FIELD,
    GROUP_SETTING_MODE_FALLBACK,
    GROUP_SETTING_MODE_OFF,
    GROUP_SETTING_MODE_REPLACE,
    WatchConfigConflict,
    effective_conditions,
    watch_check_conflict_proxy_request_timecheck,
)
from changedetectionio.store import ChangeDetectionStore

ROCK_RULE = {"operator": "in", "field": "page_filtered_text", "value": "rock"}
ZEBRA_RULE = {"operator": "in", "field": "page_filtered_text", "value": "zebra"}
ROCK_TEXT = "I saw 500 people at a rock show"


class TestGroupConditions(unittest.TestCase):
    def setUp(self):
        self.test_datastore_path = tempfile.mkdtemp()
        self.store = ChangeDetectionStore(datastore_path=self.test_datastore_path, include_default_watches=False)
        self.watch_uuid = self.store.add_watch(url="https://example.com")

    def tearDown(self):
        self.store.stop_thread = True
        time.sleep(0.5)
        shutil.rmtree(self.test_datastore_path)

    def _group(self, title, mode, conditions, match_logic=CONDITIONS_MATCH_LOGIC_DEFAULT):
        uuid = self.store.add_tag(title=title)
        group = self.store.data['settings']['application']['tags'][uuid]
        group.update({CONDITIONS_GROUP_MODE_FIELD: mode,
                      'conditions': conditions,
                      'conditions_match_logic': match_logic})
        return uuid, group

    def _put_watch_in(self, *group_uuids):
        watch = self.store.data['watching'][self.watch_uuid]
        watch['tags'] = list(group_uuids)
        return watch

    def test_a_new_group_is_off_and_changes_nothing(self):
        uuid, group = self._group('Shops', GROUP_SETTING_MODE_OFF, [ROCK_RULE])
        watch = self._put_watch_in(uuid)
        watch.update({'conditions': [ZEBRA_RULE], 'conditions_match_logic': 'ALL'})

        rules, match_logic = effective_conditions(watch, self.store)
        self.assertEqual(rules, [ZEBRA_RULE])
        self.assertEqual(match_logic, 'ALL')

    def test_replace_is_used_instead_of_the_watchs_own(self):
        uuid, group = self._group('Shops', GROUP_SETTING_MODE_REPLACE, [ROCK_RULE], match_logic='ANY')
        watch = self._put_watch_in(uuid)
        watch.update({'conditions': [ZEBRA_RULE], 'conditions_match_logic': 'ALL'})

        rules, match_logic = effective_conditions(watch, self.store)
        self.assertEqual(rules, [ROCK_RULE])
        # The match logic goes with the rules it belongs to, not with the ones it replaces
        self.assertEqual(match_logic, 'ANY')

    def test_fallback_is_only_for_a_watch_with_none_of_its_own(self):
        uuid, group = self._group('Shops', GROUP_SETTING_MODE_FALLBACK, [ROCK_RULE])
        watch = self._put_watch_in(uuid)
        watch.update({'conditions': [ZEBRA_RULE], 'conditions_match_logic': 'ALL'})

        rules, _ = effective_conditions(watch, self.store)
        self.assertEqual(rules, [ZEBRA_RULE])

        watch['conditions'] = []
        rules, _ = effective_conditions(watch, self.store)
        self.assertEqual(rules, [ROCK_RULE])

    def test_a_group_with_only_empty_rows_is_not_switched_on(self):
        uuid, group = self._group('Shops', GROUP_SETTING_MODE_REPLACE,
                                  [{"operator": None, "field": None, "value": ""}])
        watch = self._put_watch_in(uuid)
        watch.update({'conditions': [ZEBRA_RULE], 'conditions_match_logic': 'ALL'})

        rules, _ = effective_conditions(watch, self.store)
        self.assertEqual(rules, [ZEBRA_RULE])

    def test_the_rule_engine_runs_the_groups_rules(self):
        uuid, group = self._group('Shops', GROUP_SETTING_MODE_REPLACE, [ROCK_RULE])
        self._put_watch_in(uuid)

        result = execute_ruleset_against_all_plugins(current_watch_uuid=self.watch_uuid,
                                                     application_datastruct=self.store.data,
                                                     ephemeral_data={'text': ROCK_TEXT})
        self.assertTrue(result.get('result'))

        # The same page no longer passes once the group asks for something else
        group['conditions'] = [ZEBRA_RULE]
        result = execute_ruleset_against_all_plugins(current_watch_uuid=self.watch_uuid,
                                                     application_datastruct=self.store.data,
                                                     ephemeral_data={'text': ROCK_TEXT})
        self.assertFalse(result.get('result'))

    def test_two_groups_that_decide_the_conditions_differently_are_a_conflict(self):
        first_uuid, _ = self._group('Shops', GROUP_SETTING_MODE_REPLACE, [ROCK_RULE])
        second_uuid, _ = self._group('News', GROUP_SETTING_MODE_REPLACE, [ZEBRA_RULE])
        self._put_watch_in(first_uuid, second_uuid)

        with self.assertRaises(WatchConfigConflict) as raised:
            watch_check_conflict_proxy_request_timecheck(self.watch_uuid, datastore=self.store)
        self.assertEqual(raised.exception.setting, 'conditions')

    def test_two_groups_that_say_the_same_thing_are_not_a_conflict(self):
        first_uuid, _ = self._group('Shops', GROUP_SETTING_MODE_REPLACE, [ROCK_RULE])
        second_uuid, _ = self._group('News', GROUP_SETTING_MODE_REPLACE, [ROCK_RULE])
        self._put_watch_in(first_uuid, second_uuid)

        # No exception, the two agree
        watch_check_conflict_proxy_request_timecheck(self.watch_uuid, datastore=self.store)

    def test_the_preview_with_a_temporary_datastore_still_runs(self):
        # The single rule preview hands the engine a structure with no settings in it, and must not need any
        watch = self.store.data['watching'][self.watch_uuid]
        watch.update({'conditions': [ROCK_RULE], 'conditions_match_logic': 'ALL'})
        temp_app_data = {'watching': {self.watch_uuid: watch}}

        result = execute_ruleset_against_all_plugins(current_watch_uuid=self.watch_uuid,
                                                     application_datastruct=temp_app_data,
                                                     ephemeral_data={'text': ROCK_TEXT})
        self.assertTrue(result.get('result'))


if __name__ == '__main__':
    unittest.main()


def test_the_rules_and_the_mode_are_saved_on_the_group(client, datastore_path):
    """The group page posts the same rules table a watch does, with the mode that switches it on."""
    from flask import url_for

    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_tag(title='Shops')

    form_data = {
        'title': 'Shops',
        'fetch_backend': 'system',
        'conditions_group_mode': GROUP_SETTING_MODE_REPLACE,
        'conditions_match_logic': 'ALL',
        'conditions-0-operator': 'in',
        'conditions-0-field': 'page_filtered_text',
        'conditions-0-value': 'rock',
    }
    res = client.post(url_for('tags.form_tag_edit_submit', uuid=uuid), data=form_data, follow_redirects=True)
    assert b"Updated" in res.data

    group = datastore.data['settings']['application']['tags'][uuid]
    assert group['conditions_group_mode'] == GROUP_SETTING_MODE_REPLACE
    assert group['conditions_match_logic'] == 'ALL'
    assert group['conditions'] == [{'operator': 'in', 'field': 'page_filtered_text', 'value': 'rock'}]

    datastore.data['settings']['application']['tags'].clear()

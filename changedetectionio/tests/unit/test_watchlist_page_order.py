#!/usr/bin/env python3
"""The watch list hands its template the rows of one page only, and several answers that are the same for every
watch are worked out once for a whole list. Both have to give what the slow way gave."""

import itertools
import os
import time
import random
import unittest
from unittest import mock

from jinja2 import Environment

from changedetectionio.blueprint.watchlist.filters import watches_of_page
from changedetectionio.listing_scope import once_per_listing, one_listing
from changedetectionio.model import Watch


class _Row(dict):
    """Enough of a watch for the list's order: keys for what is stored, properties for what is worked out"""

    @property
    def is_pinned(self):
        return bool(self.get('pinned'))

    @property
    def list_label(self):
        return self.get('title') or self.get('url')

    @property
    def last_changed(self):
        return self.get('changed', 0)


# What the template did before, the whole list at once
_AS_BEFORE = Environment().from_string(
    "{%- set o = watches if attribute is none else watches|sort(attribute=attribute, reverse=reverse) -%}"
    "{%- set o = (o|selectattr('is_pinned')|list) + (o|rejectattr('is_pinned')|list) -%}"
    "{%- set o = o[skip:skip + per_page] if per_page else o -%}"
    "{%- for w in o -%}{{ w.n }},{%- endfor -%}"
)


def _as_before(watches, attribute, reverse, skip, per_page):
    return [int(n) for n in _AS_BEFORE.render(watches=watches, attribute=attribute, reverse=reverse, skip=skip, per_page=per_page).split(',') if n]


class TestWatchesOfPage(unittest.TestCase):

    def setUp(self):
        rnd = random.Random(7)
        self.watches = [
            _Row(n=n,
                 # Many the same, so that the order of equal ones counts
                 changed=rnd.choice([0, 0, 100, 200, 300]),
                 last_checked=rnd.randint(0, 5),
                 paused=rnd.choice([True, False]),
                 title=rnd.choice(['', 'apple', 'Apple', 'Zebra', 'banana']),
                 url=f"https://{rnd.choice('abcXYZ')}.test/{n % 4}",
                 pinned=rnd.random() < 0.15)
            for n in range(137)
        ]
        self.env = Environment()

    def test_same_rows_in_the_same_order_as_sorting_the_whole_list(self):
        attributes = [None, 'last_changed', 'last_checked', 'paused', 'list_label']
        for attribute, reverse, skip, per_page in itertools.product(attributes, [True, False], [0, 10, 50, 130, 137, 500], [0, 1, 10, 50, 500]):
            got = watches_of_page(self.watches, sort_attribute=attribute, reverse=reverse, skip=skip, per_page=per_page, jinja_env=self.env)
            self.assertEqual([w['n'] for w in got],
                             _as_before(self.watches, attribute, reverse, skip, per_page),
                             msg=f"sort={attribute} reverse={reverse} skip={skip} per_page={per_page}")

    def test_every_watch_pinned_or_none(self):
        for pinned in (True, False):
            watches = [_Row(w, pinned=pinned) for w in self.watches]
            got = watches_of_page(watches, sort_attribute='list_label', reverse=False, skip=10, per_page=10, jinja_env=self.env)
            self.assertEqual([w['n'] for w in got], _as_before(watches, 'list_label', False, 10, 10))

    def test_no_watches(self):
        self.assertEqual(watches_of_page([], sort_attribute='last_changed', reverse=True, skip=0, per_page=50, jinja_env=self.env), [])


class TestOncePerListing(unittest.TestCase):

    def test_made_each_time_when_there_is_no_listing(self):
        made = mock.Mock(side_effect=[1, 2])
        self.assertEqual(once_per_listing('k', made), 1)
        self.assertEqual(once_per_listing('k', made), 2)

    def test_made_once_for_a_listing_and_again_for_the_next(self):
        made = mock.Mock(side_effect=[1, 2, 3])
        with one_listing():
            self.assertEqual(once_per_listing('k', made), 1)
            self.assertEqual(once_per_listing('k', made), 1)
            with one_listing():
                # A listing inside one is the same listing
                self.assertEqual(once_per_listing('k', made), 1)
            self.assertEqual(once_per_listing('k', made), 1)
            self.assertEqual(once_per_listing('other', made), 2)
        with one_listing():
            self.assertEqual(once_per_listing('k', made), 3)

    def test_an_answer_of_none_is_also_made_once(self):
        made = mock.Mock(return_value=None)
        with one_listing():
            once_per_listing('k', made)
            once_per_listing('k', made)
        self.assertEqual(made.call_count, 1)

    def test_nothing_is_kept_when_the_listing_fails(self):
        made = mock.Mock(side_effect=[1, 2])
        with self.assertRaises(ValueError):
            with one_listing():
                once_per_listing('k', made)
                raise ValueError()
        self.assertEqual(once_per_listing('k', made), 2)

    def test_as_a_decorator_each_call_is_its_own_listing(self):
        made = mock.Mock(side_effect=[1, 2])

        @one_listing()
        def listing():
            return once_per_listing('k', made), once_per_listing('k', made)

        self.assertEqual(listing(), (1, 1))
        self.assertEqual(listing(), (2, 2))


class TestWatchLinkIsValidatedOnceForItsUrl(unittest.TestCase):

    def _watch(self, url):
        datastore = {'settings': {'application': {}}, 'watching': {}}
        return Watch.model(datastore_path='/tmp', __datastore=datastore, default={'url': url})

    def test_plain_url_is_looked_at_once(self):
        watch = self._watch('https://changedetection.io/page')
        with mock.patch('changedetectionio.model.Watch.is_safe_valid_url', return_value=True) as validate:
            self.assertEqual(watch.link, 'https://changedetection.io/page')
            asked = validate.call_count
            self.assertGreater(asked, 0)
            self.assertEqual(watch.link, 'https://changedetection.io/page')
            self.assertEqual(watch.label, 'https://changedetection.io/page')
            self.assertEqual(validate.call_count, asked)

    def test_a_changed_url_is_looked_at_again(self):
        watch = self._watch('https://changedetection.io/page')
        self.assertEqual(watch.link, 'https://changedetection.io/page')
        watch['url'] = 'javascript:alert(1)'
        self.assertEqual(watch.link, 'DISABLED')
        watch['url'] = 'https://changedetection.io/other'
        self.assertEqual(watch.link, 'https://changedetection.io/other')

    def test_an_unsafe_url_stays_disabled(self):
        watch = self._watch('javascript:alert(1)')
        self.assertEqual(watch.link, 'DISABLED')
        self.assertEqual(watch.link, 'DISABLED')

    def test_source_prefix_is_still_taken_off(self):
        watch = self._watch('source:https://changedetection.io/page')
        self.assertEqual(watch.link, 'https://changedetection.io/page')
        self.assertEqual(watch.link, 'https://changedetection.io/page')

    def test_asked_again_when_what_is_allowed_changes(self):
        # ALLOW_FILE_URI and the others decide what a safe URL is, an answer is for the ones it was made with
        watch = self._watch('file:///etc/hostname')
        with mock.patch('changedetectionio.model.Watch.is_safe_valid_url', side_effect=lambda url: os.getenv('ALLOW_FILE_URI') == 'true') as validate:
            with mock.patch.dict(os.environ, {'ALLOW_FILE_URI': 'false'}):
                self.assertEqual(watch.link, 'DISABLED')
                self.assertEqual(watch.link, 'DISABLED')
                self.assertEqual(validate.call_count, 1)
            with mock.patch.dict(os.environ, {'ALLOW_FILE_URI': 'true'}):
                self.assertEqual(watch.link, 'file:///etc/hostname')
                self.assertEqual(watch.link, 'file:///etc/hostname')
            with mock.patch.dict(os.environ, {'ALLOW_FILE_URI': 'false'}):
                self.assertEqual(watch.link, 'DISABLED')

    def test_a_url_with_a_template_is_rendered_every_time(self):
        watch = self._watch('https://changedetection.io/?n={{ 1 + 1 }}')
        with mock.patch('changedetectionio.model.Watch.jinja_render', side_effect=['https://changedetection.io/?n=1', 'https://changedetection.io/?n=2']) as render:
            with mock.patch('changedetectionio.model.Watch.is_safe_valid_url', return_value=True):
                self.assertEqual(watch.link, 'https://changedetection.io/?n=1')
                self.assertEqual(watch.link, 'https://changedetection.io/?n=2')
        self.assertEqual(render.call_count, 2)

    def test_a_url_that_needs_a_process_is_kept_for_a_minute(self):
        from changedetectionio.jinja2_custom import isolated_render
        watch = self._watch('https://changedetection.io/?n={% for i in range(3) %}{{ i }}{% endfor %}')
        with mock.patch.object(isolated_render, 'run_isolated', wraps=isolated_render.run_isolated) as run:
            for _ in range(5):
                self.assertEqual(watch.link, 'https://changedetection.io/?n=012')
            asked = run.call_count
            self.assertLessEqual(asked, 2)
            watch['url'] = 'https://changedetection.io/?n={% for i in range(4) %}{{ i }}{% endfor %}'
            self.assertEqual(watch.link, 'https://changedetection.io/?n=0123', "Another URL is never answered with the old link")
            asked = run.call_count
            with mock.patch('changedetectionio.model.Watch.time.monotonic', return_value=time.monotonic() + 61):
                self.assertEqual(watch.link, 'https://changedetection.io/?n=0123')
            self.assertGreater(run.call_count, asked)

    def test_the_other_link_of_a_watch_has_its_own_answer(self):
        # "Link to Open" goes through the same code with another URL
        watch = self._watch('https://changedetection.io/page')
        watch['link_to_open'] = 'https://changedetection.io/open-me'
        for _ in range(2):
            self.assertEqual(watch.link, 'https://changedetection.io/page')
            self.assertEqual(watch.open_link_override, 'https://changedetection.io/open-me')


if __name__ == '__main__':
    unittest.main()

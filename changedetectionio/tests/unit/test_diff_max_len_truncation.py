#!/usr/bin/env python3

import os
import unittest

import jinja2

from changedetectionio.diff import (
    ADDED_PLACEMARKER_CLOSED,
    ADDED_PLACEMARKER_OPEN,
    CHANGED_INTO_PLACEMARKER_CLOSED,
    CHANGED_INTO_PLACEMARKER_OPEN,
    CHANGED_PLACEMARKER_CLOSED,
    CHANGED_PLACEMARKER_OPEN,
    REMOVED_PLACEMARKER_CLOSED,
    REMOVED_PLACEMARKER_OPEN,
)
from changedetectionio.notification_service import (
    FormattableDiff,
    _truncate_diff_max_len,
)


def _strip_placemarkers(text: str) -> str:
    for marker in (
        ADDED_PLACEMARKER_OPEN,
        ADDED_PLACEMARKER_CLOSED,
        REMOVED_PLACEMARKER_OPEN,
        REMOVED_PLACEMARKER_CLOSED,
        CHANGED_PLACEMARKER_OPEN,
        CHANGED_PLACEMARKER_CLOSED,
        CHANGED_INTO_PLACEMARKER_OPEN,
        CHANGED_INTO_PLACEMARKER_CLOSED,
    ):
        text = text.replace(marker, '')
    return text


class TestTruncateDiffChars(unittest.TestCase):

    def test_plain_no_truncation_when_within_limit(self):
        self.assertEqual(_truncate_diff_max_len('hello world', 11), 'hello world')
        self.assertEqual(_truncate_diff_max_len('hello world', 50), 'hello world')
        self.assertEqual(_truncate_diff_max_len('', 10), '')

    def test_plain_truncation_adds_ellipsis_within_limit(self):
        result = _truncate_diff_max_len('abcdefghijklmno', 10)
        self.assertEqual(result, 'abcdefg...')
        self.assertEqual(len(result), 10)

        # Matches the issue example: max_len=1500 -> 1497 chars + '...'
        long_text = 'x' * 2000
        truncated = _truncate_diff_max_len(long_text, 1500)
        self.assertEqual(len(truncated), 1500)
        self.assertTrue(truncated.endswith('...'))
        self.assertEqual(truncated, 'x' * 1497 + '...')

    def test_small_and_non_positive_limits(self):
        self.assertEqual(_truncate_diff_max_len('abcdef', 3), '...')
        self.assertEqual(_truncate_diff_max_len('abcdef', 2), '..')
        self.assertEqual(_truncate_diff_max_len('abcdef', 1), '.')
        self.assertEqual(_truncate_diff_max_len('abcdef', 0), '')
        self.assertEqual(_truncate_diff_max_len('abcdef', -5), '')
        # Short strings that fit even in <= 3 chars should NOT become '...'
        self.assertEqual(_truncate_diff_max_len('ab', 2), 'ab')
        self.assertEqual(_truncate_diff_max_len('abc', 3), 'abc')

    def test_placemarkers_excluded_from_char_count(self):
        # Raw length is > 50 because of placemarkers, but visible text is only 11 chars
        wrapped = f'{ADDED_PLACEMARKER_OPEN}hello world{ADDED_PLACEMARKER_CLOSED}'
        self.assertEqual(_truncate_diff_max_len(wrapped, 11), wrapped)
        self.assertEqual(_truncate_diff_max_len(wrapped, 20), wrapped)

    def test_placemarkers_closed_cleanly_on_truncation(self):
        wrapped = f'{ADDED_PLACEMARKER_OPEN}hello world{ADDED_PLACEMARKER_CLOSED}'
        truncated = _truncate_diff_max_len(wrapped, 10)
        self.assertEqual(
            truncated,
            f'{ADDED_PLACEMARKER_OPEN}hello w{ADDED_PLACEMARKER_CLOSED}...',
        )
        self.assertEqual(_strip_placemarkers(truncated), 'hello w...')
        self.assertEqual(len(_strip_placemarkers(truncated)), 10)

    def test_truncation_at_marker_boundary_avoids_empty_marker_pair(self):
        wrapped = (
            f'{ADDED_PLACEMARKER_OPEN}abc{ADDED_PLACEMARKER_CLOSED}'
            f'{REMOVED_PLACEMARKER_OPEN}defgh{REMOVED_PLACEMARKER_CLOSED}'
        )
        # budget = 6 - 3 = 3 -> keeps 'abc' and closes ADDED, must not open REMOVED
        truncated = _truncate_diff_max_len(wrapped, 6)
        self.assertEqual(
            truncated,
            f'{ADDED_PLACEMARKER_OPEN}abc{ADDED_PLACEMARKER_CLOSED}...',
        )
        self.assertNotIn(REMOVED_PLACEMARKER_OPEN, truncated)
        self.assertEqual(_strip_placemarkers(truncated), 'abc...')

    def test_multiple_placemarker_types_balanced(self):
        wrapped = (
            f'{CHANGED_PLACEMARKER_OPEN}old value{CHANGED_PLACEMARKER_CLOSED}\n'
            f'{CHANGED_INTO_PLACEMARKER_OPEN}new longer value{CHANGED_INTO_PLACEMARKER_CLOSED}'
        )
        truncated = _truncate_diff_max_len(wrapped, 18)
        self.assertEqual(
            truncated,
            f'{CHANGED_PLACEMARKER_OPEN}old value{CHANGED_PLACEMARKER_CLOSED}\n'
            f'{CHANGED_INTO_PLACEMARKER_OPEN}new l{CHANGED_INTO_PLACEMARKER_CLOSED}...',
        )
        self.assertEqual(len(_strip_placemarkers(truncated)), 18)
        self.assertEqual(
            truncated.count(CHANGED_PLACEMARKER_OPEN),
            truncated.count(CHANGED_PLACEMARKER_CLOSED),
        )
        self.assertEqual(
            truncated.count(CHANGED_INTO_PLACEMARKER_OPEN),
            truncated.count(CHANGED_INTO_PLACEMARKER_CLOSED),
        )


class TestFormattableDiffChars(unittest.TestCase):

    def test_diff_clean_max_len_argument(self):
        prev = 'line one\nline two'
        curr = 'line one\nline two\nadded line with plenty of text here'
        d = FormattableDiff(prev, curr, include_removed=False, include_change_type_prefix=False)

        full = d()
        self.assertGreater(len(full), 20)

        truncated = d(max_len=20)
        self.assertEqual(len(truncated), 20)
        self.assertTrue(truncated.endswith('...'))
        self.assertEqual(truncated, full[:17] + '...')

        # When limit >= length, no ellipsis is added
        self.assertEqual(d(max_len=len(full)), full)
        self.assertEqual(d(max_len=len(full) + 100), full)

    def test_diff_with_placemarkers_and_lines_and_context(self):
        prev = 'ctx1\nctx2\nold line\nctx3'
        curr = 'ctx1\nctx2\nnew line one is very long\nnew line two is also very long\nctx3'
        d = FormattableDiff(prev, curr, include_removed=False)

        rendered = d(lines=3, context=1, max_len=25)
        visible = _strip_placemarkers(rendered)
        self.assertEqual(len(visible), 25)
        self.assertTrue(visible.endswith('...'))
        # Every placemarker that was opened must be closed
        for open_m, close_m in (
            (ADDED_PLACEMARKER_OPEN, ADDED_PLACEMARKER_CLOSED),
            (REMOVED_PLACEMARKER_OPEN, REMOVED_PLACEMARKER_CLOSED),
            (CHANGED_PLACEMARKER_OPEN, CHANGED_PLACEMARKER_CLOSED),
            (CHANGED_INTO_PLACEMARKER_OPEN, CHANGED_INTO_PLACEMARKER_CLOSED),
        ):
            self.assertEqual(rendered.count(open_m), rendered.count(close_m))

    def test_escape_output_runs_after_truncation(self):
        # Truncating BEFORE html_escape prevents slicing an entity like '&lt;' in half
        prev = 'before'
        curr = 'before\n<script>alert(1)</script>'
        d = FormattableDiff(
            prev,
            curr,
            escape_output=True,
            include_removed=False,
            include_change_type_prefix=False,
        )
        # '<script>alert(1)</script>' truncated to 11 visible chars -> '<script>...'
        result = d(max_len=11)
        self.assertEqual(result, '&lt;script&gt;...')

    def test_jinja2_template_calls_max_len_and_slice(self):
        prev = 'header\nbody'
        curr = 'header\nbody\nadded content that exceeds twenty characters easily'
        env = jinja2.Environment()
        ctx = {
            'diff_added': FormattableDiff(
                prev, curr, include_removed=False, include_change_type_prefix=False
            ),
            'diff_full': FormattableDiff(
                prev, curr, include_equal=True, include_change_type_prefix=False
            ),
        }

        rendered_max_len = env.from_string('{{diff_added(lines=5, context=2, max_len=20)}}').render(**ctx)
        self.assertEqual(len(rendered_max_len), 20)
        self.assertTrue(rendered_max_len.endswith('...'))

        rendered_slice = env.from_string('{{diff_full[:10]}}').render(**ctx)
        self.assertEqual(len(rendered_slice), 10)
        self.assertFalse(rendered_slice.endswith('...'))

    def test_htmlcolor_and_markdown_balanced_after_truncation(self):
        from changedetectionio.notification.handler import replace_placemarkers_in_text

        prev = 'before line'
        curr = 'before line\nbrand new very long added line here'
        d = FormattableDiff(prev, curr, escape_output=True, include_removed=False)
        truncated = d(max_len=15)

        html_out = replace_placemarkers_in_text(truncated, 'mailto://a@example.com', 'htmlcolor')
        self.assertNotIn('_PLACEMARKER_', html_out)
        self.assertEqual(html_out.count('<span'), html_out.count('</span>'))
        self.assertTrue(html_out.endswith('</span>...'))

        md_out = replace_placemarkers_in_text(truncated, 'mailto://a@example.com', 'markdown')
        self.assertNotIn('_PLACEMARKER_', md_out)
        self.assertTrue(md_out.endswith('...'))

    def test_common_fields_template_documents_max_len_and_slice(self):
        template_path = os.path.join(
            os.path.dirname(__file__), '..', '..', 'templates', '_common_fields.html'
        )
        with open(template_path, 'r', encoding='utf-8') as f:
            source = f.read()

        # Verify template parses cleanly with Jinja2 and documents both forms
        env = jinja2.Environment()
        env.parse(source)
        self.assertIn('max_len=', source)
        self.assertIn('diff_added(lines=5, context=2, max_len=1500)', source)
        self.assertIn('{{diff_full[:3000]}}', source)


if __name__ == '__main__':
    unittest.main()

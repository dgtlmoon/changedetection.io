#!/usr/bin/env python3
import unittest
from types import SimpleNamespace

from changedetectionio import html_tools

# A page whose <link> elements give five distinct href attribute values, so a multi-match
# filter has something to separate. Paraphrased from #4477.
LINK_PAGE = """<html><head>
<link rel="apple-touch-icon" href="/static/apple-touch/wikipedia.png">
<link rel="icon" href="/static/favicon/wikipedia.ico">
<link rel="license" href="//creativecommons.org/licenses/by-sa/4.0/">
<link rel="stylesheet" href="//upload.wikimedia.org/style.css">
<link rel="alternate" href="https://wikis.world/@wikipedia">
</head><body>Page body</body></html>"""

HREFS = ['/static/apple-touch/wikipedia.png',
         '/static/favicon/wikipedia.ico',
         '//creativecommons.org/licenses/by-sa/4.0/',
         '//upload.wikimedia.org/style.css',
         'https://wikis.world/@wikipedia']


class TestSourceTypeFilterSeparator(unittest.TestCase):
    """#4477: a `source:` watch runs an XPath/CSS filter over more than one match.

    processor.py passes append_pretty_line_formatting=not self.watch.is_source_type_url, and
    for a `source:` watch the filtered text is then kept verbatim instead of going through
    html_to_text(). So TEXT_FILTER_LIST_LINE_SUFFIX ('<br>') cannot be used - it would show
    up as literal text - and the previous code added no separator at all, which ran every
    match into the next on a single line.
    """

    def test_xpath_multiple_matches_are_one_per_line(self):
        filtered = html_tools.xpath_filter(
            xpath_filter='//link/@href',
            html_content=LINK_PAGE,
            append_pretty_line_formatting=False,
        )

        self.assertNotIn('<br>', filtered, "'<br>' would leak into a source: snapshot as text")
        self.assertEqual(HREFS, filtered.splitlines())

    def test_xpath1_multiple_matches_are_one_per_line(self):
        filtered = html_tools.xpath1_filter(
            xpath_filter='//link/@href',
            html_content=LINK_PAGE,
            append_pretty_line_formatting=False,
        )

        self.assertNotIn('<br>', filtered)
        self.assertEqual(HREFS, filtered.splitlines())

    def test_css_multiple_matches_are_one_per_line(self):
        filtered = html_tools.include_filters(
            include_filters='link',
            html_content=LINK_PAGE,
            append_pretty_line_formatting=False,
        )

        self.assertNotIn('<br>', filtered)
        self.assertEqual(5, len(filtered.splitlines()))
        for href in HREFS:
            self.assertIn(href, filtered)

    def test_single_match_gets_no_separator(self):
        """One match means there is nothing to separate, so no leading newline either."""
        filtered = html_tools.xpath_filter(
            xpath_filter='//link[@rel="icon"]/@href',
            html_content=LINK_PAGE,
            append_pretty_line_formatting=False,
        )

        self.assertEqual('/static/favicon/wikipedia.ico', filtered)

    def test_no_matches_gets_empty_output(self):
        filtered = html_tools.xpath_filter(
            xpath_filter='//link[@rel="does-not-exist"]/@href',
            html_content=LINK_PAGE,
            append_pretty_line_formatting=False,
        )

        self.assertEqual('', filtered)

    def test_xpath_element_matches_are_not_double_spaced(self):
        """xpath_filter serialises elements with etree.tostring(pretty_print=True), which
        already ends each match with a newline. The separator must not add a second one,
        which would leave every matched element separated by a blank line.

        The page is written without whitespace between the <link> elements on purpose: the
        newline between them in LINK_PAGE is the element's own tail, and tostring emits it,
        so the output is single-spaced regardless of which separator is used."""
        compact = '<html><head>' + ''.join(
            f'<link rel="x" href="{href}">' for href in HREFS) + '</head></html>'

        for filtered in (
            html_tools.xpath_filter(xpath_filter='//link', html_content=compact,
                                    append_pretty_line_formatting=False),
            html_tools.xpath1_filter(xpath_filter='//link', html_content=compact,
                                     append_pretty_line_formatting=False),
        ):
            self.assertNotIn('<br>', filtered)
            self.assertNotIn('\n\n', filtered, 'matched elements must not be double-spaced')
            self.assertEqual(5, len(filtered.splitlines()))
            for href in HREFS:
                self.assertIn(href, filtered)

    def test_xpath_element_matches_match_the_pre_fix_spacing(self):
        """Element matches must come out exactly as they did before this branch, i.e. the
        separator is a no-op for them and only attribute/text() matches are affected."""
        compact = '<html><head>' + ''.join(
            f'<link rel="x" href="{href}">' for href in HREFS) + '</head></html>'

        filtered = html_tools.xpath_filter(xpath_filter='//link', html_content=compact,
                                          append_pretty_line_formatting=False)
        self.assertEqual('\n'.join(f'<link rel="x" href="{href}">' for href in HREFS) + '\n',
                         filtered)


class TestFilterSeparatorHelper(unittest.TestCase):
    """The separator decision itself, including the unchanged Inscriptis path."""

    def test_first_match_never_gets_a_separator(self):
        for pretty in (True, False):
            self.assertEqual('', html_tools.filter_match_separator(pretty, "", None))
            self.assertEqual('', html_tools.filter_match_separator(pretty, "", 'div'))

    def test_pretty_path_keeps_using_the_br_marker(self):
        self.assertEqual(html_tools.TEXT_FILTER_LIST_LINE_SUFFIX,
                         html_tools.filter_match_separator(True, 'something', None))

    def test_pretty_path_leaves_tags_that_break_a_line_alone(self):
        for tag in html_tools.FILTER_TAGS_WITH_OWN_NEWLINE:
            self.assertEqual('', html_tools.filter_match_separator(True, 'something', tag))

    def test_non_pretty_path_uses_a_newline(self):
        self.assertEqual("\n", html_tools.filter_match_separator(False, 'something', None))
        # Even for tags that would break a line under Inscriptis - it never runs here, and a
        # '<br>' is not a newline in the verbatim text.
        self.assertEqual("\n", html_tools.filter_match_separator(False, 'something', 'div'))

    def test_non_pretty_path_adds_nothing_when_output_already_ends_on_a_newline(self):
        """xpath element matches are already newline-terminated by etree.tostring."""
        self.assertEqual('', html_tools.filter_match_separator(False, '<link>\n', 'link'))
        self.assertEqual('', html_tools.filter_match_separator(False, '<link>\n', None))


class TestSeveralFilters(unittest.TestCase):
    """Each line of 'CSS/JSONPath/JQ/XPath Filters' starts on its own line in the filtered text."""

    HTML_PAGE = '<html><body><span class="weight">10 kg</span><a href="/buy">Buy</a><b class="stock">5 left</b><p>Text</p></body></html>'
    JSON_PAGE = '{"price": 10, "stock": 5}'

    def _text(self, filters, content, content_type='text/html', is_source=False):
        from changedetectionio.processors.magic import guess_stream_type
        from changedetectionio.processors.text_json_diff.processor import ContentProcessor

        class FakeWatch(dict):
            is_source_type_url = is_source

        content_processor = ContentProcessor(
            fetcher=SimpleNamespace(screenshot=None, xpath_data=None),
            watch=FakeWatch(render_anchor_tag_content=False),
            filter_config=SimpleNamespace(include_filters=filters, has_include_filters=True, has_subtractive_selectors=False),
            datastore=None)
        return content_processor.filter_to_text(content, guess_stream_type(content_type, content))[1]

    def test_html(self):
        for filters in (['.weight', '.stock'],
                        ['//span/text()', '//b/text()'],
                        ['xpath1://span/text()', 'xpath1://b/text()'],
                        ['//span/text()', '.stock']):
            with self.subTest(filters=filters):
                self.assertEqual('10 kg\n5 left', self._text(filters, self.HTML_PAGE))

        self.assertEqual('/buy\n5 left', self._text(['//a/@href', '.stock'], self.HTML_PAGE))

    def test_html_adds_no_line_before_a_tag_that_breaks_one(self):
        self.assertEqual(self._text(['span, p'], self.HTML_PAGE), self._text(['span', 'p'], self.HTML_PAGE))

    def test_filter_without_a_match_adds_nothing(self):
        self.assertEqual('10 kg\n5 left', self._text(['.gone', '.weight', '.gone', '.stock', '.gone'], self.HTML_PAGE))

    def test_json(self):
        self.assertEqual('10\n5', self._text(['json:$.price', 'json:$.stock'], self.JSON_PAGE, 'application/json'))
        # Found inside a page, this one is converted to text afterwards
        page = f'<html><body><script type="application/json">{self.JSON_PAGE}</script></body></html>'
        self.assertEqual('10\n5', self._text(['json:$.price', 'json:$.stock'], page))

    def test_source_and_xml_have_no_br(self):
        self.assertEqual('/buy\n5 left', self._text(['//a/@href', '//b/text()'], self.HTML_PAGE, is_source=True))
        xml = '<?xml version="1.0"?><item><price>10</price><stock>5</stock></item>'
        self.assertEqual('10\n5', self._text(['//price/text()', '//stock/text()'], xml, 'application/xml'))


if __name__ == '__main__':
    unittest.main()

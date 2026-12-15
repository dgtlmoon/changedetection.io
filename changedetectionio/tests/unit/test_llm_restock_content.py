#!/usr/bin/env python3
"""
Unit tests for the LLM restock fallback's prompt-content building (no LLM call needed):

  * _extract_jsonld() keeps only JSON-LD blocks carrying price/stock info, dropping noise
    (breadcrumbs, site metadata) that otherwise crowds out the useful data.
  * _strip_html() sends the page's visible text IN ADDITION to that structured metadata —
    the real/visible price is often not in JSON-LD (placeholder "0").
  * the result cache evicts oldest-first and stays bounded.

Run from the tests/ directory:
    python -m unittest unit/test_llm_restock_content.py
"""
import unittest

from changedetectionio.processors.restock_diff.plugins import llm_restock as m


PRODUCT_LD = '{"@type":"Product","offers":{"price":"319.01","priceCurrency":"CZK","availability":"http://schema.org/InStock"}}'
BREADCRUMB_LD = '{"@type":"BreadcrumbList","itemListElement":[{"name":"a"},{"name":"b"}]}'

HTML = f"""
<html><head>
<script type="application/ld+json">{PRODUCT_LD}</script>
<script type="application/ld+json">{BREADCRUMB_LD}</script>
</head><body>
<nav>menu junk links</nav>
<h1>Olejovy filtr</h1>
<div class="price">319,01 Kc</div>
<button>Add to cart</button>
</body></html>
"""


class TestLLMRestockContent(unittest.TestCase):
    def test_jsonld_keeps_price_block_drops_breadcrumb(self):
        jsonld = m._extract_jsonld(HTML)
        self.assertIn('319.01', jsonld)            # product/price block kept
        self.assertIn('availability', jsonld)
        self.assertNotIn('BreadcrumbList', jsonld)  # noise dropped
        self.assertNotIn('itemListElement', jsonld)

    def test_strip_html_includes_both_metadata_and_visible_text(self):
        out = m._strip_html(HTML, max_chars=500)
        # structured metadata for context...
        self.assertIn('priceCurrency', out)
        # ...AND the visible page text (where the real price often actually lives)
        self.assertIn('319,01', out)
        self.assertIn('Add to cart', out)

    def test_strip_html_metadata_never_eats_whole_budget(self):
        # Even with a tiny budget, visible text must still get a share (metadata capped to half).
        big_meta_html = '<script type="application/ld+json">' + '{"price":"1",' + 'x' * 5000 + '}' + \
                        '</script><body><p>VISIBLE_TEXT_MARKER add to cart</p></body>'
        out = m._strip_html(big_meta_html, max_chars=400)
        self.assertLessEqual(len(out), 400)
        self.assertIn('VISIBLE_TEXT_MARKER', out)

    def test_result_cache_is_bounded_fifo(self):
        m._LLM_RESULT_CACHE.clear()
        for i in range(m._LLM_RESULT_CACHE_MAX + 25):
            m.restock_cache_put(f'key{i}', {'price': i})
        self.assertEqual(len(m._LLM_RESULT_CACHE), m._LLM_RESULT_CACHE_MAX)
        self.assertIsNone(m.restock_cache_get('key0'))                       # oldest evicted
        self.assertIsNotNone(m.restock_cache_get(f'key{m._LLM_RESULT_CACHE_MAX + 24}'))  # newest kept
        m._LLM_RESULT_CACHE.clear()


class TestLLMRestockPageIsReadOnce(unittest.TestCase):
    """GHSA-4rm6-9cr5-fp96: the page is what a monitored site sent. Openers that are never closed made the
    comment/script/tag patterns start over from each of them, 80KB took seconds and 1MB many minutes."""

    def test_unclosed_openers_do_not_take_longer_with_every_opener(self):
        import time
        for unit in ('<!--', '<script>', '<style>x', '<script', '<', '<script type="application/ld+json">',
                     '<script type="application/ld+json"'):
            page = unit * (300_000 // len(unit))
            started = time.time()
            m._html_text(page)
            m._extract_jsonld(page)
            # 300KB of these was minutes before, and is a few hundredths of a second now
            self.assertLess(time.time() - started, 5, f"300KB of {unit!r}")

    def test_the_text_of_a_normal_page_is_as_before(self):
        page = ('<html><head><style>p{color:red}</style><script type="text/javascript">var a = "<b>";</script></head>'
                '<body><!-- a <b>comment</b>\n over lines --><p class="x">Price:&nbsp;<b>49</b> &amp; in stock</p>'
                '<SCRIPT>ignored()</SCRIPT></body></html>')
        self.assertEqual(m._html_text(page), 'Price: 49 & in stock')

    def test_what_is_opened_and_never_closed_runs_to_the_end(self):
        self.assertEqual(m._html_text('<p>kept</p><!-- never closed <p>not text</p>'), 'kept')
        self.assertEqual(m._html_text('<p>kept</p><script>never.closed() <p>not text</p>'), 'kept')
        jsonld = m._extract_jsonld(f'<script type="application/ld+json">{PRODUCT_LD}')
        self.assertIn('319.01', jsonld)

    def test_a_page_that_takes_too_long_sends_nothing(self):
        import regex
        from unittest import mock

        def too_long(*args, **kwargs):
            self.assertIn('timeout', kwargs, "Every pattern over the page runs with the regex timeout")
            raise TimeoutError()

        with mock.patch.object(regex, 'sub', too_long), mock.patch.object(regex, 'findall', too_long):
            self.assertEqual(m._html_text('<p>Price 49</p>'), '')
            self.assertEqual(m._extract_jsonld(HTML), '')
            self.assertEqual(m._strip_html(HTML), '')


if __name__ == '__main__':
    unittest.main()

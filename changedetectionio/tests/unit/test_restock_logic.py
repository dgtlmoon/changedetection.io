#!/usr/bin/env python3

# run from dir above changedetectionio/ dir
# python3 -m unittest changedetectionio.tests.unit.test_restock_logic

import unittest
import os

import changedetectionio.processors.restock_diff.processor as restock_diff

# mostly
class TestDiffBuilder(unittest.TestCase):

    def test_logic(self):
        assert restock_diff.is_between(number=10, lower=9, upper=11) == True, "Between 9 and 11"
        assert restock_diff.is_between(number=10, lower=0, upper=11) == True, "Between 9 and 11"
        assert restock_diff.is_between(number=10, lower=None, upper=11) == True, "Between None and 11"
        assert not restock_diff.is_between(number=12, lower=None, upper=11) == True, "12 is not between None and 11"

    def test_itemprop_availability_opengraph_fallback(self):
        """Availability/currency missing from JSON-LD should be filled from OpenGraph
        (Facebook commerce 'product:availability' / 'product:price:currency' meta tags)."""
        html_content = """<!DOCTYPE html>
        <html prefix="og: https://ogp.me/ns# product: https://ogp.me/ns/product#">
        <head>
        <meta property="og:type" content="product">
        <meta property="og:title" content="Some Product">
        <meta property="product:availability" content="in stock">
        <meta property="product:price:currency" content="EUR">
        <script type="application/ld+json">
        {"@context": "https://schema.org", "@type": "Product", "name": "Some Product",
         "offers": {"@type": "Offer", "price": "155.55"}}
        </script>
        </head>
        <body><h1>Some Product</h1></body>
        </html>"""

        value = restock_diff.get_itemprop_availability(html_content)
        assert value.get('price') == 155.55, "price should be found via JSON-LD"
        assert value.get('currency') == 'EUR', "currency should be found via OpenGraph fallback"
        # Normalised the same way a schema.org value is, so that the in-stock matcher
        # (which looks for 'instock') sees it. OpenGraph spells it 'in stock'.
        assert value.get('availability') == 'instock', "availability should be found via OpenGraph fallback and normalised"
        assert any(s in value.get('availability') for s in ['instock', 'instoreonly']), \
            "a product advertised as available must read as in stock, not out of stock"

    def test_availability_as_text_is_normalised(self):
        """Availability written as text ("In stock") has to come out as 'instock', the form the in-stock matcher
        looks for, also when price and availability are both found without extruct."""
        page = '<html><head>{}</head><body>{}</body></html>'
        json_ld = '<script type="application/ld+json">{{"@type": "Product", "offers": {{"@type": "Offer", "price": "19.99", "availability": "{}"}}}}</script>'
        opengraph = '<meta property="og:price:amount" content="19.99"><meta property="og:availability" content="{}">'
        microdata = '<div itemscope itemtype="https://schema.org/Offer"><span itemprop="price">19.99</span> <span itemprop="availability">{}</span></div>'

        for raw, expected in [("In stock", 'instock'), ("Out of stock", 'outofstock'), ("https://schema.org/InStock", 'instock')]:
            for html_content in [page.format(json_ld.format(raw), ''), page.format(opengraph.format(raw), ''), page.format('', microdata.format(raw))]:
                with self.subTest(raw=raw, html_content=html_content):
                    value = restock_diff.extract_itemprop_availability_safe(html_content)
                    self.assertEqual(value.get('price'), 19.99)
                    self.assertEqual(value.get('availability'), expected)

    def test_price_decimal_comma(self):
        """A decimal comma ("39,99", common for EUR) must not be stripped into 3999"""
        from changedetectionio.processors.restock_diff import Restock
        from changedetectionio.processors.restock_diff.pure_python_extractor import extract_metadata_pure_python, query_price_availability

        for raw, expected in [("39,99", 39.99), ("12.56", 12.56), ("1.299,00", 1299.0), ("1,299.00", 1299.0),
                              ("1,299", 1299.0), ("€ 39,99", 39.99), ("$159", 159.0), ("159", 159.0),
                              # Dots as the only thousands separators (IDR, VND, CLP..), used to raise NumberFormatError
                              ("1.299.000", 1299000.0), ("Rp 1.299.000", 1299000.0), ("12.345.678", 12345678.0),
                              # ..but one group alone could be a decimal, so it stays as it was
                              ("1.299", 1.299),
                              # Indian lakh/crore grouping (INR), with and without a decimal part
                              ("1,29,900", 129900.0), ("₹1,00,000", 100000.0), ("12,34,567", 1234567.0), ("₹ 12,34,567.50", 1234567.5),
                              # The dot of a currency abbreviation is not a decimal point, "Rs. 1299" used to be read as 0.1299
                              ("Rs. 1299", 1299.0), ("Rs.499", 499.0), ("Rs. 1,299", 1299.0), ("Rs. 1,29,900.00", 129900.0),
                              ("Rs. 1.299.000", 1299000.0), ("1299 kr.", 1299.0), ("$.99", 0.99)]:
            assert Restock().parse_currency(raw) == expected, f"parse_currency({raw!r})"

            microdata = f"""<div itemscope itemtype="http://schema.org/Product"><div itemprop="offers" itemscope itemtype="http://schema.org/Offer">
            <meta itemprop="priceCurrency" content="EUR"><meta itemprop="price" content="{raw}"></div></div>"""
            ld_json = f"""<script type="application/ld+json">{{"@context": "https://schema.org", "@type": "Product", "name": "Some Product",
             "offers": {{"@type": "Offer", "price": "{raw}", "priceCurrency": "EUR"}}}}</script>"""
            microdata_text = f"""<div itemscope itemtype="http://schema.org/Product"><span itemprop="price">{raw}</span></div>"""

            assert restock_diff.get_itemprop_availability(microdata).get('price') == expected, f"microdata {raw!r}"
            assert restock_diff.get_itemprop_availability(ld_json).get('price') == expected, f"JSON-LD {raw!r}"
            assert query_price_availability(extract_metadata_pure_python(ld_json)).get('price') == expected, f"pure python JSON-LD {raw!r}"
            assert query_price_availability(extract_metadata_pure_python(microdata_text)).get('price') == expected, f"pure python microdata text {raw!r}"

if __name__ == '__main__':
    unittest.main()

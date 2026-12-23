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
                              ("Rs. 1.299.000", 1299000.0), ("1299 kr.", 1299.0), ("$.99", 0.99),
                              # A dash in place of the cents, used to raise NumberFormatError
                              ("39,-", 39.0), ("1.299,-", 1299.0), ("€ 39,-", 39.0), ("39.-", 39.0), ("1,299.-", 1299.0),
                              ("39,-€", 39.0), ("39,--", 39.0), ("1.299.-", 1299.0), ("1,299,-", 1299.0),
                              # Three decimals (fuel prices) are not thousands
                              ("0.999", 0.999), ("€ 0.999", 0.999), ("1.659 €", 1.659), ("1.659 kr.", 1.659), ("Rs.39", 39.0),
                              ("1 299,00 kr", 1299.0), ("1'299.00", 1299.0),
                              # A space between the thousands (Scandinavian, French..) is one price, not two numbers. Pages
                              # mostly have it as a no-break space (\u00a0), a narrow one (\u202f) or a thin space (\u2009)
                              ("1\u00a0299,00 kr", 1299.0), ("1\u202f299,00 kr", 1299.0), ("1\u2009299,00 kr", 1299.0),
                              ("1 299 kr", 1299.0), ("1\u00a0299\u00a0kr", 1299.0), ("12 999,50 kr.", 12999.5),
                              ("1 234 567,89 kr", 1234567.89), ("kr 1 299,00", 1299.0), ("1 299 SEK", 1299.0),
                              ("1 299,- kr", 1299.0), ("1 299:-", 1299.0), ("1\u00a0299,00\u00a0€", 1299.0), ("1 299.00 €", 1299.0),
                              ("-1 299,00 kr", -1299.0),
                              # Danish: a dot between the thousands and a decimal comma
                              ("1.299,00 kr.", 1299.0), ("kr. 1.299,00", 1299.0), ("DKK 1.299,-", 1299.0),
                              # Read by ourselves because price_parser gets them wrong, see _PRICE_PARSER_GETS_WRONG
                              (",89 €", 0.89), ("€ ,89", 0.89), ("CHF 1\u2019299.00", 1299.0), ("1299,000", 1299.0),
                              ("1,299.000", 1299.0), ("1.234.567,890", 1234567.89), ("KWD 1.500", 1.5),
                              ("B/.39", 39.0), ("S/.39.90", 39.9), ("Rs.1299/-", 1299.0), ("Rs. 1,299/-", 1299.0)]:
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

    def test_price_not_a_single_price(self):
        from changedetectionio.processors.restock_diff import Restock

        assert Restock().parse_currency("-5.00") == -5.0
        assert Restock().parse_currency("-$5,50") == -5.5
        assert Restock().parse_currency("R$ -2,00") == -2.0
        for raw in ["", " ", "Call for price", "Free"]:
            assert Restock().parse_currency(raw) is None, f"parse_currency({raw!r})"
        # Taking the first price of a range would silently track the wrong thing
        for raw in ["10-20", "10.00 - 20.00", "€10 \u2013 20", "$1,299.00 - $1,399.00", "10 EUR - 20 EUR", "39,- - 49,-"]:
            with self.assertRaises(ValueError):
                Restock().parse_currency(raw)

if __name__ == '__main__':
    unittest.main()

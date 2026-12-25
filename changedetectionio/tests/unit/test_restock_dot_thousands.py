import unittest

from changedetectionio.processors.restock_diff import Restock


class TestDotThousandsPrice(unittest.TestCase):
    def test_price_dot_thousands_separators(self):
        for raw, expected in [("1.299.000", 1299000.0), ("Rp 1.299.000", 1299000.0), ("12.500.000 \u20ab", 12500000.0)]:
            assert Restock().parse_currency(raw) == expected, f"parse_currency({raw!r})"


if __name__ == '__main__':
    unittest.main()

#!/usr/bin/env python3
"""
The low/typical/high price summary of restock watches (price graph and the MCP restock_status tool).

Run from the tests/ directory:
    python -m unittest unit/test_restock_price_summary.py
"""
import unittest

from changedetectionio.processors.restock_diff.difference import compute_price_summary, watch_price_summary


def _series(*prices):
    return [{'timestamp': 1700000000 + i, 'price': p, 'in_stock': True} for i, p in enumerate(prices)]


def _watch(price):
    return {'restock': {'in_stock': True, 'price': price, 'currency': 'CZK'}}


class TestPriceSummary(unittest.TestCase):

    def test_no_prices(self):
        self.assertIsNone(compute_price_summary([]))
        self.assertIsNone(compute_price_summary(_series(None, None)))

    def test_single_price_is_not_enough_history(self):
        for series in (_series(337.0), _series(337.0, None, None)):
            summary = compute_price_summary(series)
            self.assertEqual(summary['status'], 'not_enough_history')
            self.assertIsNone(summary['all_time_low'])

    def test_price_that_never_changed_is_typical(self):
        summary = compute_price_summary(_series(337.0, 337.0, 337.0))
        self.assertEqual(summary['status'], 'typical')
        self.assertIs(summary['all_time_low'], False)

    def test_low_typical_high(self):
        for prices, status, all_time_low in (
                ((489.9, 389.9), 'low', True),
                ((389.9, 489.9), 'high', False),
                ((100.0, 200.0, 300.0, 200.0), 'typical', False),
        ):
            summary = compute_price_summary(_series(*prices))
            self.assertEqual((summary['status'], summary['all_time_low']), (status, all_time_low), prices)

    def test_price_now_without_a_snapshot(self):
        # The page had no price for a while and then came back at another one, no snapshot is saved for that
        series = _series(529.9, None, None)
        summary = watch_price_summary(_watch(949.9), series)
        self.assertEqual((summary['current'], summary['min'], summary['max']), (949.9, 529.9, 949.9))
        self.assertEqual((summary['status'], summary['all_time_low']), ('high', False))
        self.assertEqual(len(series), 3, "the series itself stays one per snapshot")

        summary = watch_price_summary(_watch(399.9), series)
        self.assertEqual((summary['status'], summary['all_time_low']), ('low', True))

    def test_price_now_with_a_snapshot_is_counted_once(self):
        series = _series(489.9, 389.9)
        for price in (389.9, '389.9'):
            self.assertEqual(watch_price_summary(_watch(price), series), compute_price_summary(series))

    def test_no_usable_price_now(self):
        series = _series(489.9, 389.9)
        for watch in (_watch(None), _watch(''), {'restock': None}, {}):
            self.assertEqual(watch_price_summary(watch, series), compute_price_summary(series))
        self.assertIsNone(watch_price_summary(_watch(79.0), []), "no recorded prices, no history")


if __name__ == '__main__':
    unittest.main()

#!/usr/bin/env python3

# run from dir above changedetectionio/ dir
# python3 -m unittest changedetectionio.tests.unit.test_diff_repeated_lines

import unittest

from changedetectionio import diff


def result(price, title):
    # One search result as html_to_text renders it: a blank line after every line,
    # and the same short lines on every result
    return [f"* ${price}.00", "", title, "", "In stock", "", "+ Free shipping", "", "+ 1 year warranty", ""]


def page(results):
    return "\n".join(line for one in results for line in one)


def titles_in(output):
    return {line.strip() for line in output.splitlines() if "Widget" in line or "Gadget" in line}


class TestDiffRepeatedLines(unittest.TestCase):

    def test_one_new_item_among_repeated_items(self):
        # 5 products listed 8 times each: no line of a result is unique, and each one is on more
        # than 1% of this 400 line page, so difflib's autojunk heuristic had no line left to
        # anchor on and the whole page came out as replaced
        before = [result(100 + (n // 8) * 5, f"Widget, series {n // 8}") for n in range(40)]
        after = [result(99, "Gadget, new")] + before

        output = diff.render_diff(page(before), page(after), include_equal=False, include_removed=False,
                                  include_change_type_prefix=False)

        self.assertEqual(titles_in(output), {"Gadget, new"})

    def test_item_moved_to_the_top(self):
        # A result moved from the middle to the top must not drag other results into the diff
        before = [result(100 + n, f"Widget {n}") for n in range(40)]
        after = [result(99, "Gadget, new"), before[30]] + before[:30] + before[31:]

        output = diff.render_diff(page(before), page(after), include_equal=False, include_removed=False,
                                  include_change_type_prefix=False)

        self.assertEqual(titles_in(output), {"Gadget, new", "Widget 30"})


if __name__ == '__main__':
    unittest.main()

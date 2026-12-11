"""The snapshot stored by the added/removed/replaced line filters has to keep the
old text and the new text of a partially changed line on separate lines.
"""

from changedetectionio.processors.text_json_diff.processor import perform_site_check


class StubWatch:
    """Only the three watch methods that _apply_diff_filtering touches."""

    def __init__(self, previous_text):
        self.previous_text = previous_text
        self.saved_before_filters = None

    def get(self, key, default=None):
        return default

    def get_last_fetched_text_before_filters(self):
        return self.previous_text

    def save_last_text_fetched_before_filters(self, contents):
        self.saved_before_filters = contents


def test_partially_changed_line_is_not_glued_together():
    processor = perform_site_check.__new__(perform_site_check)
    watch = StubWatch('Price: 10 USD\nfoo')

    filtered = processor._apply_diff_filtering(watch, 'Price: 12 USD\nfoo', 'Price: 12 USD\nfoo')

    assert filtered == 'Price: 10 USD\nPrice: 12 USD'
    assert '1012' not in filtered

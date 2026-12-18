"""The snapshot stored by the added/removed/replaced line filters has to keep the
new text of a replaced line, and the next check has to diff that snapshot against
the previous one at word level.
"""

from changedetectionio import diff
from changedetectionio.diff import ADDED_PLACEMARKER_CLOSED, ADDED_PLACEMARKER_OPEN, \
    REMOVED_PLACEMARKER_CLOSED, REMOVED_PLACEMARKER_OPEN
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


def _filtered(previous_text, newest_text):
    processor = perform_site_check.__new__(perform_site_check)
    watch = StubWatch(previous_text)
    return processor._apply_diff_filtering(watch, newest_text, newest_text)


def test_partially_changed_line_is_stored_as_its_new_text():
    filtered = _filtered('Price: 10 USD\nfoo', 'Price: 12 USD\nfoo')

    assert filtered == 'Price: 12 USD'
    assert '1012' not in filtered


def test_whole_line_replacement_is_stored_as_its_new_text():
    filtered = _filtered('color: red\nfoo', 'theme: dark\nfoo')

    assert filtered == 'theme: dark'


def test_diff_of_two_stored_snapshots_keeps_the_value_on_one_line():
    # Each stored snapshot holds the value that was fetched at that check.
    stored_after_ten = _filtered('Price: 9 USD', 'Price: 10 USD')
    stored_after_twelve = _filtered(stored_after_ten, 'Price: 12 USD')

    assert stored_after_ten == 'Price: 10 USD'
    assert stored_after_twelve == 'Price: 12 USD'

    rendered = diff.render_diff(stored_after_ten, stored_after_twelve, include_equal=False, word_diff=True)

    assert rendered == (
        f'Price: {REMOVED_PLACEMARKER_OPEN}10{REMOVED_PLACEMARKER_CLOSED}'
        f'{ADDED_PLACEMARKER_OPEN}12{ADDED_PLACEMARKER_CLOSED} USD'
    )

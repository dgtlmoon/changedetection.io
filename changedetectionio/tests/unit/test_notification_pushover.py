from apprise.plugins.pushover import PushoverHTMLReducer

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
from changedetectionio.notification.handler import apply_service_tweaks


def test_pushover_preserves_diff_colors_after_html_reduction():
    body = '\n'.join([
        f'{REMOVED_PLACEMARKER_OPEN}removed{REMOVED_PLACEMARKER_CLOSED}',
        f'{ADDED_PLACEMARKER_OPEN}added{ADDED_PLACEMARKER_CLOSED}',
        f'{CHANGED_PLACEMARKER_OPEN}old{CHANGED_PLACEMARKER_CLOSED}',
        f'{CHANGED_INTO_PLACEMARKER_OPEN}new{CHANGED_INTO_PLACEMARKER_CLOSED}',
    ])
    _, rendered, title = apply_service_tweaks('pover://token@user', body, 'Price', 'htmlcolor')
    reduced = PushoverHTMLReducer().reduce(rendered)

    assert reduced == '<br>'.join([
        '<font color="#b30000">removed</font>',
        '<font color="#406619">added</font>',
        '<font color="#b30000">old</font>',
        '<font color="#406619">new</font>',
    ])
    assert title == 'Price'

    _, plain, _ = apply_service_tweaks('pover://token@user', body, 'Price', 'text')
    assert plain == '(removed) removed\n(added) added\n(changed) old\n(into) new'

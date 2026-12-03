#!/usr/bin/env python3
"""The `sidebar_mode` UI setting -> <body> class mapping.

Guards the contract in flask_app.get_sidebar_mode_class(): only the modes declared in
blueprint/menu_modes.py produce a body class, and anything else (a value from before the
mode rename, hand-edited JSON) falls back to the default instead of reaching the template.
"""

from changedetectionio.blueprint.menu_modes import (
    MENU_SIDEBAR_ACTIONMODES,
    MENU_SIDEBAR_ACTIONMODES_DEFAULT,
)

MODE_BODY_CLASSES = {
    'expandable': 'actionsidebar-minimal',
    'pinned-expanded': 'actionside-bar-on actionsidebar-expanded',
    'minimal': 'actionsidebar-minimal actionsidebar-no-expand',
}


def test_every_mode_is_offered_and_mapped(client, live_server, measure_memory_usage):
    """Every declared mode is selectable in Settings and has a body class of its own."""
    modes = [choice for choice, _label in MENU_SIDEBAR_ACTIONMODES]
    assert set(modes) == set(MODE_BODY_CLASSES), "menu_modes.py and this test have drifted"
    assert MENU_SIDEBAR_ACTIONMODES_DEFAULT in modes

    settings_page = client.get("/settings").data.decode()
    for mode in modes:
        assert f'value="{mode}"' in settings_page, f"'{mode}' not offered in the settings form"

    datastore = live_server.app.config['DATASTORE']
    for mode, expected in MODE_BODY_CLASSES.items():
        datastore.data['settings']['application']['ui']['sidebar_mode'] = mode
        assert f'<body class="{expected} ' in client.get("/").data.decode(), \
            f"'{mode}' should render body class '{expected}'"


def test_unknown_mode_falls_back_to_default(client, live_server, measure_memory_usage):
    """Stale/garbage values never reach the template - they resolve to the default mode."""
    datastore = live_server.app.config['DATASTORE']
    expected = MODE_BODY_CLASSES[MENU_SIDEBAR_ACTIONMODES_DEFAULT]

    for bogus in ('collapsed', 'pinned', '', None, 'evil" onload=alert(1)'):
        datastore.data['settings']['application']['ui']['sidebar_mode'] = bogus
        body = client.get("/").data.decode()
        assert f'<body class="{expected} ' in body, f"{bogus!r} should fall back to '{expected}'"

    del datastore.data['settings']['application']['ui']['sidebar_mode']
    assert f'<body class="{expected} ' in client.get("/").data.decode()


def test_sidebar_counts_are_capped(client, live_server, measure_memory_usage):
    """A badge count past 999 reads '999+', so the badge keeps its place on the collapsed rail."""
    capped = live_server.app.jinja_env.filters['format_count_capped']
    assert [capped(n) for n in (0, None, 7, 999, 1000, 123456, '1316')] == ['0', '0', '7', '999', '999+', '999+', '999+']

    res = client.get("/")
    # The count badges of the rail go through the filter, and "Checking now" keeps a label that the collapsed rail can drop
    assert b'<span class="checking-now-label">' in res.data
    # Nothing queued: the count is in the page for realtime.js to fill, but not shown
    assert b'style="display: none">0</span>' in res.data

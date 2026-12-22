"""
A watch's icon is shown wherever the watch is named: its row in the watch list, the heading of its edit page
and the top bar of its preview/history pages - one macro (templates/_favicon.html) for all of them, and all
of them follow the "Favicons Enabled" setting.
"""
from bs4 import BeautifulSoup
from flask import url_for

from .util import delete_all_watches

SVG_BASE64 = 'PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHdpZHRoPSIxIiBoZWlnaHQ9IjEiLz4='


def _icons(client, uuid):
    """The icon of each place, None where there is none"""
    pages = {
        'list': (url_for('watchlist.index'), f'tr[data-watch-uuid="{uuid}"] .title-col img.favicon'),
        'edit': (url_for('ui.ui_edit.edit_page', uuid=uuid), 'h2.edit-form-heading img.favicon'),
        'preview': (url_for('ui.ui_preview.preview_page', uuid=uuid), '.header .current-diff-url img.favicon'),
        'history': (url_for('ui.ui_diff.diff_history_page', uuid=uuid), '.header .current-diff-url img.favicon'),
    }
    found = {}
    for name, (url, selector) in pages.items():
        res = client.get(url, follow_redirects=True)
        assert res.status_code == 200, name
        found[name] = BeautifulSoup(res.data, 'html.parser').select_one(selector)
    return found


def test_watch_icon_beside_its_name(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True})
    watch = datastore.data['watching'][uuid]
    watch.save_history_blob('First', 1700000000, 'first')
    watch.save_history_blob('Second', 1700000060, 'second')
    icon_url = url_for('static_content', group='favicon', filename=uuid)

    # No icon saved: the list keeps the place (so the titles stay in line), a heading has nothing
    icons = _icons(client, uuid)
    assert icons['list'] is not None and not icons['list'].get('data-src')
    assert icons['edit'] is None and icons['preview'] is None and icons['history'] is None

    watch.bump_favicon(url="favicon.svg", favicon_base_64=SVG_BASE64)
    icons = _icons(client, uuid)
    for name, icon in icons.items():
        assert icon is not None, name
        assert icon.get('data-src') == icon_url, name
        # Sized by the text beside it in a heading, its own box in the list
        assert ('favicon-inline' in icon['class']) == (name != 'list'), name
    # Before the name, inside the link/heading that names the watch
    assert icons['edit'].parent.get_text(strip=True).startswith('Edit watch: ')
    assert icons['preview'].find_next_sibling('span') is not None

    # "Favicons Enabled" switched off: nowhere
    datastore.data['settings']['application']['ui']['favicons_enabled'] = False
    assert all(icon is None for icon in _icons(client, uuid).values())

    datastore.data['settings']['application']['ui']['favicons_enabled'] = True
    delete_all_watches(client)

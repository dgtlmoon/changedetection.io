#!/usr/bin/env python3
"""The `skin` UI setting: off by default, and when on, one attribute and one stylesheet.

The file format and its checks are covered in tests/unit/test_skins.py.
"""

import os

import pytest
from flask import url_for

SKIN = 'id: mine\nname: Mine\nskin_format: 1\nlight:\n  color-text: "#123456"\ndark:\n  color-text: "#abcdef"\n'


@pytest.fixture
def my_skin(live_server):
    """A skin file in the datastore, as someone installing one by hand would add it."""
    datastore = live_server.app.config['DATASTORE']
    skins_dir = os.path.join(datastore.datastore_path, 'skins')
    os.makedirs(skins_dir, exist_ok=True)
    path = os.path.join(skins_dir, 'mine.yml')
    with open(path, 'w') as f:
        f.write(SKIN)
    yield 'mine'
    datastore.data['settings']['application']['ui']['skin'] = ''
    os.unlink(path)


def test_no_skin_by_default(client, live_server, my_skin, measure_memory_usage):
    """An install that never chose a skin gets the page it always got."""
    page = client.get(url_for("watchlist.index")).data.decode()
    assert 'data-skin' not in page
    assert '/skin/' not in page

    settings_page = client.get(url_for("settings.settings_page")).data.decode()
    assert 'name="application-ui-skin"' in settings_page
    assert 'value="mine"' in settings_page, "An installed skin should be offered"


def test_selected_skin_is_linked_and_served(client, live_server, my_skin, measure_memory_usage):
    datastore = live_server.app.config['DATASTORE']
    datastore.data['settings']['application']['ui']['skin'] = 'mine'
    try:
        page = client.get(url_for("watchlist.index")).data.decode()
        assert 'data-skin="mine"' in page
        css_url = url_for('skin_css', skin_id='mine')
        assert f'href="{css_url}?v=mine-' in page

        res = client.get(css_url)
        assert res.status_code == 200
        assert res.mimetype == 'text/css'
        assert b'html[data-skin="mine"][data-darkmode="true"]{--color-text:#abcdef}' in res.data

        # A revalidation is answered without a body
        res = client.get(css_url, headers={'If-None-Match': res.headers['ETag']})
        assert res.status_code == 304
        assert not res.data
    finally:
        datastore.data['settings']['application']['ui']['skin'] = ''


def test_a_broken_skin_and_a_missing_one(client, live_server, my_skin, measure_memory_usage):
    datastore = live_server.app.config['DATASTORE']
    skins_dir = os.path.join(datastore.datastore_path, 'skins')
    os.makedirs(skins_dir, exist_ok=True)
    with open(os.path.join(skins_dir, 'broken.yml'), 'w') as f:
        f.write('id: broken\nname: Broken\nskin_format: 1\nlight:\n  color-text: "url(//evil.example)"\n')

    try:
        settings_page = client.get(url_for("settings.settings_page")).data.decode()
        assert 'value="mine"' in settings_page
        assert 'value="broken"' not in settings_page

        assert b'--color-text:#123456' in client.get(url_for('skin_css', skin_id='mine')).data
        assert client.get(url_for('skin_css', skin_id='broken')).status_code == 404
        assert client.get(url_for('skin_css', skin_id='no-such-skin')).status_code == 404

        # A setting that names a skin which is gone leaves the page without one
        datastore.data['settings']['application']['ui']['skin'] = 'no-such-skin'
        assert 'data-skin' not in client.get(url_for("watchlist.index")).data.decode()
    finally:
        datastore.data['settings']['application']['ui']['skin'] = ''
        os.unlink(os.path.join(skins_dir, 'broken.yml'))


def test_border_style_takes_one_of_a_few_words(client, live_server, my_skin, measure_memory_usage):
    skins_dir = os.path.join(live_server.app.config['DATASTORE'].datastore_path, 'skins')
    os.makedirs(skins_dir, exist_ok=True)
    lined = os.path.join(skins_dir, 'lined.yml')
    try:
        with open(lined, 'w') as f:
            f.write('id: lined\nname: Lined\nskin_format: 1\ntokens:\n  border-style-on-page: solid\n')
        assert b'--border-style-on-page:solid' in client.get(url_for('skin_css', skin_id='lined')).data

        # Not a colour or a size, so its own short list: anything else is refused like any other bad value
        with open(lined, 'w') as f:
            f.write('id: lined\nname: Lined\nskin_format: 1\ntokens:\n  border-style-on-page: "solid; background: url(//evil.example)"\n')
        assert client.get(url_for('skin_css', skin_id='lined')).status_code == 404
    finally:
        os.unlink(lined)


def test_skin_is_saved_from_settings_and_served_on_login_page(client, live_server, my_skin, measure_memory_usage):
    datastore = live_server.app.config['DATASTORE']
    res = client.post(
        url_for("settings.settings_page"),
        data={
            "application-ui-skin": "mine",
            "application-empty_pages_are_a_change": "",
            "requests-time_between_check-minutes": 180,
            "application-fetch_backend": "html_requests",
        },
        follow_redirects=True,
    )
    assert b"Settings updated." in res.data
    assert datastore.data['settings']['application']['ui']['skin'] == 'mine'

    res = client.post(
        url_for("settings.settings_page"),
        data={
            "application-ui-skin": "not-installed",
            "requests-time_between_check-minutes": 180,
            "application-fetch_backend": "html_requests",
        },
        follow_redirects=True,
    )
    assert b"Settings updated." not in res.data
    assert datastore.data['settings']['application']['ui']['skin'] == 'mine'

    # With a password set, a visitor who is not logged in still gets the skin's stylesheet
    datastore.data['settings']['application']['password'] = 'not-a-real-hash'
    try:
        with live_server.app.test_client() as anonymous:
            assert anonymous.get(url_for('skin_css', skin_id='mine')).status_code == 200
            assert 'data-skin="mine"' in anonymous.get(url_for('login')).data.decode()
    finally:
        datastore.data['settings']['application']['password'] = False
        datastore.data['settings']['application']['ui']['skin'] = ''


def test_skin_font_file_is_served_and_nothing_else(client, live_server, my_skin, measure_memory_usage):
    """The @font-face URL of the stylesheet leads to the font, with or without a login; other names do not."""
    from urllib.parse import urljoin
    import re

    datastore = live_server.app.config['DATASTORE']
    skins_dir = os.path.join(datastore.datastore_path, 'skins')
    os.makedirs(os.path.join(skins_dir, 'mine'), exist_ok=True)
    font_path = os.path.join(skins_dir, 'mine', 'reading.woff2')
    other_path = os.path.join(skins_dir, 'mine', 'other.woff2')
    try:
        for path in (font_path, other_path):
            with open(path, 'wb') as f:
                f.write(b'wOF2 pretend font')
        with open(os.path.join(skins_dir, 'mine.yml'), 'w') as f:
            f.write(SKIN + 'fonts:\n  - family: Reading\n    file: reading.woff2\ntokens:\n  font-family-heading: "Reading, serif"\n')

        css_url = url_for('skin_css', skin_id='mine')
        css = client.get(css_url).data.decode()
        assert '--font-family-heading:Reading, serif' in css
        font_url = urljoin(css_url, re.search(r'src:url\("([^"]+)"\)', css).group(1))
        assert font_url == url_for('skin_asset', skin_id='mine', filename='reading.woff2')

        res = client.get(font_url)
        assert res.status_code == 200
        assert res.data == b'wOF2 pretend font'
        assert res.headers['Content-Type'] == 'font/woff2'
        assert res.headers['X-Content-Type-Options'] == 'nosniff'
        assert client.get(font_url, headers={'If-None-Match': res.headers['ETag']}).status_code == 304

        # Not fetched ahead of the page unless the skin asks for it, then by the very address the stylesheet has
        datastore.data['settings']['application']['ui']['skin'] = 'mine'
        assert 'rel="preload"' not in client.get(url_for("watchlist.index")).data.decode()
        with open(os.path.join(skins_dir, 'mine.yml'), 'w') as f:
            f.write(SKIN + 'fonts:\n  - family: Reading\n    file: reading.woff2\n    preload: true\n'
                           '  - family: Reading\n    file: other.woff2\n    style: italic\n')
        page = client.get(url_for("watchlist.index")).data.decode()
        assert f'<link rel="preload" as="font" type="font/woff2" href="{font_url}" crossorigin>' in page
        assert page.count('rel="preload"') == 1
        with open(os.path.join(skins_dir, 'mine.yml'), 'w') as f:
            f.write(SKIN + 'fonts:\n  - family: Reading\n    file: reading.woff2\ntokens:\n  font-family-heading: "Reading, serif"\n')

        # There, but not declared by the skin
        assert client.get(url_for('skin_asset', skin_id='mine', filename='other.woff2')).status_code == 404
        for bad in ('/static/skinasset/mine/..%2Fmine.yml', '/static/skinasset/mine/mine.yml', '/static/skinasset/../mine/reading.woff2',
                    '/static/skinasset/mine/%2e%2e/%2e%2e/secret.txt', '/static/skinasset/nosuch/reading.woff2',
                    '/static/skinasset/mine/reading.woff2%00.png'):
            assert client.get(bad).status_code in (404, 308), bad

        # The login page wears the skin, so its font is given out before login
        datastore.data['settings']['application']['password'] = 'x'
        try:
            assert client.get(font_url).status_code == 200
        finally:
            datastore.data['settings']['application']['password'] = False
    finally:
        datastore.data['settings']['application']['ui']['skin'] = ''
        for path in (font_path, other_path):
            if os.path.exists(path):
                os.unlink(path)
        os.rmdir(os.path.join(skins_dir, 'mine'))


def test_skin_brand_replaces_name_logo_and_favicon(client, live_server, my_skin, measure_memory_usage):
    """With a `brand:` in the selected skin the page carries its name, logo and favicon; without one, ours."""
    datastore = live_server.app.config['DATASTORE']
    skins_dir = os.path.join(datastore.datastore_path, 'skins')
    os.makedirs(os.path.join(skins_dir, 'mine'), exist_ok=True)
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    files = [os.path.join(skins_dir, 'mine', n) for n in ('logo.svg', 'logo-dark.svg', 'favicon.png')]
    try:
        for path in files:
            with open(path, 'wb') as f:
                f.write(svg)

        # Selected, but the skin has no brand: still our name, logo text and favicons
        datastore.data['settings']['application']['ui']['skin'] = 'mine'
        res = client.get(url_for("watchlist.index"))
        assert b'<title>Change Detection' in res.data
        assert b'favicon-32x32.png' in res.data
        assert b'is-branded' not in res.data

        with open(os.path.join(skins_dir, 'mine.yml'), 'w') as f:
            f.write(SKIN + 'brand:\n  name: Acme Monitor\n  logo: logo.svg\n  logo_dark: logo-dark.svg\n  favicon: favicon.png\n')
        res = client.get(url_for("watchlist.index"))
        page = res.data.decode()
        logo_url = url_for('skin_asset', skin_id='mine', filename='logo.svg')
        assert '<title>Acme Monitor' in page
        assert f'<link rel="icon" href="{url_for("skin_asset", skin_id="mine", filename="favicon.png")}">' in page
        assert 'favicon-32x32.png' not in page
        assert 'is-branded' in page
        assert f'src="{logo_url}" alt="Acme Monitor"' in page
        # Twice: the sidebar and the mobile menu's drawer are the same partial
        assert page.count(f'src="{logo_url}" alt="Acme Monitor"') >= 2
        assert url_for('skin_asset', skin_id='mine', filename='logo-dark.svg') in page
        assert 'ChangeDetection.io intelligent' not in page

        # The image itself: an SVG can carry script, so it is sent in a way that never runs it
        res = client.get(logo_url)
        assert res.status_code == 200
        assert res.headers['Content-Type'].startswith('image/svg+xml')
        assert res.headers['Content-Security-Policy'].startswith('sandbox;')
        assert "default-src 'none'" in res.headers['Content-Security-Policy']
        assert res.headers['X-Content-Type-Options'] == 'nosniff'

        # A favicon alone: the tab's icon is the skin's, the name and the sidebar are still ours
        with open(os.path.join(skins_dir, 'mine.yml'), 'w') as f:
            f.write(SKIN + 'brand:\n  favicon: favicon.png\n')
        page = client.get(url_for("watchlist.index")).data.decode()
        assert f'<link rel="icon" href="{url_for("skin_asset", skin_id="mine", filename="favicon.png")}">' in page
        assert '<title>Change Detection' in page
        assert 'is-branded' not in page
        assert 'ChangeDetection.io intelligent' in page

        # A name alone: text in the sidebar, our favicons stay
        with open(os.path.join(skins_dir, 'mine.yml'), 'w') as f:
            f.write(SKIN + 'brand:\n  name: Acme Monitor\n  short_name: ACME\n  logo_small: logo.svg\n')
        page = client.get(url_for("watchlist.index")).data.decode()
        # Opened: the name. Minimized: the small logo, which wins over the short name
        assert '<span id="logo-expanded">Acme Monitor</span>' in page
        assert f'<span id="logo-short"><img class="brand-logo " src="{logo_url}"' in page

        with open(os.path.join(skins_dir, 'mine.yml'), 'w') as f:
            f.write(SKIN + 'brand:\n  name: Acme Monitor\n  short_name: ACME\n')
        page = client.get(url_for("watchlist.index")).data.decode()
        assert '<span id="logo-short">ACME</span>' in page
        assert 'favicon-32x32.png' in page

        # Not selected: nothing of it
        datastore.data['settings']['application']['ui']['skin'] = ''
        page = client.get(url_for("watchlist.index")).data.decode()
        assert 'Acme Monitor' not in page and '<title>Change Detection' in page
    finally:
        for path in files:
            if os.path.exists(path):
                os.unlink(path)
        os.rmdir(os.path.join(skins_dir, 'mine'))


def test_skin_switches_the_status_column_on_and_the_setting_wins(client, live_server, my_skin, measure_memory_usage):
    """`layout.watchlist_status_column` is the Status column's default with that skin, what the user chose stays."""
    from changedetectionio.realtime.socket_server import render_watch_list_row

    datastore = live_server.app.config['DATASTORE']
    ui = datastore.data['settings']['application']['ui']
    path = os.path.join(datastore.datastore_path, 'skins', 'mine.yml')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))
    try:
        # A skin without the switch changes nothing: the column is there, as without a skin
        ui['skin'] = 'mine'
        assert b'<th scope="col" class="col-watch-state">' in client.get(url_for("watchlist.index")).data

        # A skin may do without it
        with open(path, 'w') as f:
            f.write(SKIN + 'layout:\n  watchlist_status_column: false\n')
        assert b'col-watch-state' not in client.get(url_for("watchlist.index")).data
        # The row sent to open pages agrees with the page
        assert 'col-watch-state' not in render_watch_list_row(datastore.data['watching'][uuid], datastore)

        # "On" in Settings is the user's word against the skin's
        ui['watchlist_status_column'] = 'on'
        assert b'<th scope="col" class="col-watch-state">' in client.get(url_for("watchlist.index")).data
        assert 'col-watch-state' in render_watch_list_row(datastore.data['watching'][uuid], datastore)

        # The skin is not selected: its switch is nobody's default
        ui['watchlist_status_column'] = ''
        ui['skin'] = ''
        assert b'<th scope="col" class="col-watch-state">' in client.get(url_for("watchlist.index")).data
    finally:
        ui['watchlist_status_column'] = ''
        ui['skin'] = ''
        with open(path, 'w') as f:
            f.write(SKIN)


def test_a_skins_switches_are_classes_on_the_page(client, live_server, my_skin, measure_memory_usage):
    """Each switch that is on is a class on <html>, for the skin's own stylesheet to act on. One that is not a switch is not."""
    datastore = live_server.app.config['DATASTORE']
    ui = datastore.data['settings']['application']['ui']
    path = os.path.join(datastore.datastore_path, 'skins', 'mine.yml')
    datastore.add_watch(url=url_for('test_endpoint', _external=True))

    # A skin that names no switch has the default look's: the Status column and nothing else
    ui['skin'] = 'mine'
    page = client.get(url_for("watchlist.index")).data.decode()
    assert 'class="layout-watchlist-status-column"' in page.split('<head>')[0]
    # What a skin's stylesheet needs to turn a row's actions into links: the word apart from its icon (still
    # there for a screen reader when it is not shown), and a name for each action
    assert '<span class="btn-label">Recheck</span>' in page
    assert 'edit-link' in page

    with open(path, 'w') as f:
        # The last one was a switch once, its styles are for a skin's stylesheet now: ignored, the skin still loads
        f.write(SKIN + 'layout:\n  button_icons: true\n  watchlist_status_column: false\n  watchlist_actions_as_links: true\n')
    page = client.get(url_for("watchlist.index")).data.decode()
    assert 'class="layout-button-icons"' in page
    assert 'layout-watchlist-actions-as-links' not in page

    # A skin with every switch off has no such class at all
    with open(path, 'w') as f:
        f.write(SKIN + 'layout:\n  watchlist_status_column: false\n')
    assert 'layout-' not in client.get(url_for("watchlist.index")).data.decode().split('<head>')[0]

    ui['skin'] = ''
    assert 'layout-button-icons' not in client.get(url_for("watchlist.index")).data.decode()


def test_skin_switches_that_change_what_is_rendered(client, live_server, my_skin, measure_memory_usage):
    """The address under a watch's title and the Save button with an icon: there with the switch, not without."""
    from changedetectionio.realtime.socket_server import render_watch_list_row

    datastore = live_server.app.config['DATASTORE']
    ui = datastore.data['settings']['application']['ui']
    path = os.path.join(datastore.datastore_path, 'skins', 'mine.yml')
    url = url_for('test_endpoint', _external=True)
    uuid = datastore.add_watch(url=url, extras={'title': 'My page'})
    try:
        ui['skin'] = 'mine'
        assert b'class="watch-url"' not in client.get(url_for("watchlist.index")).data
        assert b'has-btn-icon' not in client.get(url_for("settings.settings_page")).data

        with open(path, 'w') as f:
            f.write(SKIN + 'layout:\n  watchlist_url_under_title: true\n  button_icons: true\n')
        assert f'<div class="watch-url">{url}</div>' in client.get(url_for("watchlist.index")).data.decode()
        # The row sent to open pages agrees with the page
        assert 'class="watch-url"' in render_watch_list_row(datastore.data['watching'][uuid], datastore)

        settings_page = client.get(url_for("settings.settings_page")).data.decode()
        assert 'name="save_button" value="Save"' in settings_page and 'has-btn-icon' in settings_page
        # And it still saves
        res = client.post(url_for("settings.settings_page"),
                          data={"application-empty_pages_are_a_change": "", "requests-time_between_check-minutes": 180,
                                "application-fetch_backend": "html_requests", "application-ui-skin": "mine", "save_button": "Save"},
                          follow_redirects=True)
        assert b"Settings updated." in res.data
    finally:
        ui['skin'] = ''
        datastore.delete(uuid)


def test_a_package_skins_stylesheet_is_linked_and_served(client, live_server, my_skin, tmp_path, measure_memory_usage):
    """A skin from a package brings a stylesheet: linked after the variables, served as CSS, refused when it loads anything."""
    from changedetectionio import pluggy_interface
    from changedetectionio.plugin_api import hookimpl

    package_dir = tmp_path / 'package'
    (package_dir / 'theirs').mkdir(parents=True)
    (package_dir / 'theirs.yml').write_text('id: theirs\nname: Theirs\nskin_format: 1\nstylesheet: skin.css\n')
    css_file = package_dir / 'theirs' / 'skin.css'
    css_file.write_text('html[data-skin="theirs"] .tabs li { border: 1px solid var(--color-border-panel); }\n')

    class SkinPlugin:
        @hookimpl
        def register_skins(self):
            return str(package_dir)

    plugin = SkinPlugin()
    pluggy_interface.plugin_manager.register(plugin)
    ui = live_server.app.config['DATASTORE'].data['settings']['application']['ui']
    try:
        ui['skin'] = 'theirs'
        page = client.get(url_for("watchlist.index")).data.decode()
        assert '/static/skinasset/theirs/skin.css?v=theirs-' in page
        # After the variables, so its rules can use them and win over the app's own
        assert page.index('/skin/theirs/skin.css') < page.index('/static/skinasset/theirs/skin.css')

        address = url_for('skin_asset', skin_id='theirs', filename='skin.css')
        res = client.get(address)
        assert res.status_code == 200
        assert res.mimetype == 'text/css'
        assert res.headers['X-Content-Type-Options'] == 'nosniff'
        assert 'sandbox' in res.headers['Content-Security-Policy']
        assert b'.tabs li' in res.data
        assert client.get(address, headers={'If-None-Match': res.headers['ETag']}).status_code == 304

        # The file changes into one that asks for an address: not served, not even to a browser that has the old copy
        css_file.write_text('input[value^="a"] { background: url(https://evil.example/a); }\n')
        assert client.get(address).status_code == 404
        assert client.get(address, headers={'If-None-Match': res.headers['ETag']}).status_code == 404

        # A skin in the datastore has no stylesheet to link or to ask for
        assert client.get(url_for('skin_asset', skin_id='mine', filename='skin.css')).status_code == 404
        ui['skin'] = 'mine'
        assert '.css?v=mine-' not in client.get(url_for("watchlist.index")).data.decode().replace('/skin/mine/skin.css', '')
    finally:
        ui['skin'] = ''
        pluggy_interface.plugin_manager.unregister(plugin)


def test_the_default_looks_own_switches(client, live_server, my_skin, measure_memory_usage):
    """default.yml: what applies without a skin, what a skin starts from, and not a skin to pick."""
    from changedetectionio import skins

    datastore = live_server.app.config['DATASTORE']
    ui = datastore.data['settings']['application']['ui']
    own_default = os.path.join(datastore.datastore_path, 'skins', 'default.yml')
    url = url_for('test_endpoint', _external=True)
    uuid = datastore.add_watch(url=url, extras={'title': 'My page'})
    untitled = datastore.add_watch(url=url + '?untitled')
    try:
        # As shipped it names every switch, and the one that is on is the watch list's Status column
        assert set(skins.skin_layout()) == set(skins.LAYOUT_SWITCHES)
        assert [name for name, on in skins.skin_layout().items() if on] == ['watchlist_status_column']
        page = client.get(url_for("watchlist.index")).data.decode()
        assert 'class="watch-url"' not in page and 'class="layout-watchlist-status-column"' in page.split('<head>')[0]
        assert 'default' not in dict(skins.available_skins())
        assert b'value="default"' not in client.get(url_for("settings.settings_page")).data

        # An address standing in for a title is marked, for the font of addresses. A title is not
        assert page.count('class="watch-title title-is-url"') == 1
        assert page.count('class="watch-title"') == 1

        # The install's own copy in its data directory takes the place of ours, with no skin selected
        with open(own_default, 'w') as f:
            f.write('id: default\nname: Default\nskin_format: 1\nlayout:\n  watchlist_url_under_title: true\n')
        page = client.get(url_for("watchlist.index")).data.decode()
        assert f'<div class="watch-url">{url}</div>' in page
        assert 'class="layout-watchlist-url-under-title"' in page
        # Still no skin: no attribute, no stylesheet of a skin
        assert 'data-skin=' not in page and '/skin/' not in page

        # A selected skin starts from it and changes what it names
        ui['skin'] = 'mine'
        assert 'class="watch-url"' in client.get(url_for("watchlist.index")).data.decode()
        with open(os.path.join(datastore.datastore_path, 'skins', 'mine.yml'), 'w') as f:
            f.write(SKIN + 'layout:\n  watchlist_url_under_title: false\n')
        assert 'class="watch-url"' not in client.get(url_for("watchlist.index")).data.decode()
    finally:
        ui['skin'] = ''
        if os.path.exists(own_default):
            os.unlink(own_default)
        datastore.delete(uuid)
        datastore.delete(untitled)


def test_skin_from_the_address_is_kept_for_this_browser(client, live_server, my_skin, measure_memory_usage):
    """`?skin=<id>` draws the page in an installed skin and this browser keeps it; nothing else may be asked for."""
    datastore = live_server.app.config['DATASTORE']
    skins_dir = os.path.join(datastore.datastore_path, 'skins')
    mine_css = url_for('skin_css', skin_id='mine').encode()
    broken = os.path.join(skins_dir, 'broken.yml')
    with open(broken, 'w') as f:
        f.write('id: broken\nname: Broken\nskin_format: 1\nlight:\n  color-text: "url(http://elsewhere.test/)"\n')
    try:
        assert mine_css not in client.get(url_for("watchlist.index")).data

        # Not a skin here, not an id at all, or one that fails its checks: the page as it was, nothing kept
        for asked in ('nosuchskin', '../mine', 'mine.yml', 'MINE', 'broken', 'mine/../../secret'):
            res = client.get(url_for("watchlist.index", skin=asked))
            # 400: an install with a request guard in front refuses an address with ../../ in it before the
            # app sees it, which is as good
            assert res.status_code in (200, 400), asked
            assert b'/skin/' not in res.data, asked
        assert b'/skin/' not in client.get(url_for("watchlist.index")).data

        # Asked for: that page and the ones after it, in this browser only
        assert mine_css in client.get(url_for("watchlist.index", skin='mine')).data
        assert mine_css in client.get(url_for("watchlist.index")).data
        assert mine_css in client.get(url_for("settings.settings_page")).data
        assert not datastore.data['settings']['application']['ui'].get('skin'), "Nothing is saved"
        with live_server.app.test_client() as another_browser:
            assert mine_css not in another_browser.get(url_for("watchlist.index")).data
        # Something that is not a skin leaves what is kept
        assert mine_css in client.get(url_for("watchlist.index", skin='nosuchskin')).data

        # The address wins over what is kept, and is what is kept from then on
        assert mine_css not in client.get(url_for("watchlist.index", skin='default')).data
        assert mine_css not in client.get(url_for("watchlist.index")).data

        # A skin is the setting: the built-in look can be kept over it, and asking for the setting's own forgets that
        datastore.data['settings']['application']['ui']['skin'] = 'mine'
        assert mine_css in client.get(url_for("watchlist.index")).data
        assert mine_css not in client.get(url_for("watchlist.index", skin='')).data
        assert mine_css not in client.get(url_for("watchlist.index")).data
        assert mine_css in client.get(url_for("watchlist.index", skin='mine')).data
        with client.session_transaction() as kept:
            assert 'skin' not in kept
        assert datastore.data['settings']['application']['ui']['skin'] == 'mine'

        # Saving Settings forgets what is kept: what is chosen there is what shows, not what was being looked at
        assert mine_css not in client.get(url_for("watchlist.index", skin='default')).data
        res = client.post(url_for("settings.settings_page"), data={
            "application-ui-skin": "mine",
            "application-empty_pages_are_a_change": "",
            "requests-time_between_check-minutes": 180,
            "application-fetch_backend": "html_requests",
        }, follow_redirects=True)
        assert b"Settings updated." in res.data
        assert datastore.data['settings']['application']['ui']['skin'] == 'mine'
        assert mine_css in client.get(url_for("watchlist.index")).data
        with client.session_transaction() as kept:
            assert 'skin' not in kept

        # The kept skin is removed from the install: the setting again
        datastore.data['settings']['application']['ui']['skin'] = ''
        assert mine_css in client.get(url_for("watchlist.index", skin='mine')).data
        os.rename(os.path.join(skins_dir, 'mine.yml'), os.path.join(skins_dir, 'mine.gone'))
        try:
            assert b'/skin/' not in client.get(url_for("watchlist.index")).data
        finally:
            os.rename(os.path.join(skins_dir, 'mine.gone'), os.path.join(skins_dir, 'mine.yml'))
    finally:
        os.unlink(broken)
        with client.session_transaction() as kept:
            kept.pop('skin', None)

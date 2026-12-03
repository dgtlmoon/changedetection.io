#!/usr/bin/env python3
"""Skin files (changedetectionio/skins): what a skin may say, and what comes out as CSS.

A skin can come from anyone, so the checks here are the security boundary: nothing but our
own variable names and plain colours/sizes may reach the stylesheet we write.
"""

import os

import pytest

from changedetectionio import skins


def write_skin(datastore_path, skin_id, body):
    os.makedirs(os.path.join(datastore_path, 'skins'), exist_ok=True)
    with open(os.path.join(datastore_path, 'skins', f'{skin_id}.yml'), 'w', encoding='utf-8') as f:
        f.write(body)


MINIMAL = 'id: mine\nname: Mine\nskin_format: 1\n'


@pytest.fixture(autouse=True)
def tmp_datastore(tmp_path):
    """The app tells the skins module where its datastore is at startup, here that is the test's own directory."""
    skins.use_datastore(str(tmp_path))
    yield
    skins.use_datastore(None)


def test_the_app_is_its_own_first_skins_plugin(tmp_path):
    """The datastore's skins folder is offered by the app's own register_skins, ahead of any package's."""
    from changedetectionio.pluggy_interface import get_plugin_skin_directories, plugin_manager

    assert get_plugin_skin_directories()[0] == os.path.join(str(tmp_path), 'skins')
    assert plugin_manager.get_name(skins) == 'builtin_skins'
    # The hook is not told where the datastore is, a plugin only says where its own files are
    assert plugin_manager.hook.register_skins.spec.argnames == ()
    # An empty datastore, no skins: none ships with the app
    assert skins.available_skins() == []


def test_skins_from_a_plugin_and_the_datastore_is_laid_over_it(tmp_path, monkeypatch):
    """A package offers skins with the register_skins hook. A datastore file of the same id is laid over it:
    what it names wins, what it leaves out stays the package's, and the package's files stay the package's."""
    from changedetectionio import pluggy_interface
    from changedetectionio.plugin_api import hookimpl

    package_dir = tmp_path / 'package'
    package_dir.mkdir()
    (package_dir / 'theirs.yml').write_text(
        'id: theirs\nname: From a package\nskin_format: 1\nstylesheet: skin.css\n'
        'tokens:\n  common-round-border: 12px\n  size-unread-dot: 5px\nlight:\n  color-background-page: "#111111"\n'
        'layout:\n  button_icons: true\n  watchlist_url_under_title: true\n')
    (package_dir / 'theirs').mkdir()
    (package_dir / 'theirs' / 'skin.css').write_text('html[data-skin="theirs"] .box { margin: 0 }\n')
    datastore_path = tmp_path / 'datastore'
    datastore_path.mkdir()
    skins.use_datastore(str(datastore_path))

    class SkinPlugin:
        @hookimpl
        def register_skins(self):
            return str(package_dir)

    plugin = SkinPlugin()
    pluggy_interface.plugin_manager.register(plugin)
    try:
        assert skins.available_skins() == [('theirs', 'From a package')]
        # Both sources are offered side by side
        write_skin(str(datastore_path), 'mine', MINIMAL)
        assert skins.available_skins() == [('theirs', 'From a package'), ('mine', 'Mine')]
        os.unlink(os.path.join(datastore_path, 'skins', 'mine.yml'))

        package_file = str(package_dir / 'theirs.yml')
        assert skins.skin_path('theirs') == package_file
        before = skins.skin_etag('theirs')

        # Three lines and what is changed, the rest is the package's
        write_skin(str(datastore_path), 'theirs',
                   'id: theirs\nname: My own\nskin_format: 1\ntokens:\n  size-unread-dot: 9px\ndark:\n  color-background-page: "#222222"\n'
                   'layout:\n  button_icons: false\n')
        assert skins.available_skins() == [('theirs', 'My own')]
        skin = skins.load_skin('theirs')
        assert skin['tokens'] == {'common-round-border': '12px', 'size-unread-dot': '9px'}
        assert skin['light'] == {'color-background-page': '#111111'}
        assert skin['dark'] == {'color-background-page': '#222222'}
        assert skin['layout'] == {'button_icons': False, 'watchlist_url_under_title': True}
        assert skins.skin_layout('theirs') == dict(DEFAULT_SWITCHES, button_icons=False, watchlist_url_under_title=True)
        # Its files are still the package's, and a change of either file is a change of the skin
        assert skin['stylesheet'] == 'skin.css'
        assert skins.skin_path('theirs') == package_file
        assert skins.skin_asset_path('theirs', 'skin.css')[0] == str(package_dir / 'theirs')
        assert skins.skin_etag('theirs') != before

        # A copy of the package's whole file is fine there too: its stylesheet line is the package's business
        write_skin(str(datastore_path), 'theirs', (package_dir / 'theirs.yml').read_text().replace('12px', '2px'))
        assert skins.load_skin('theirs')['tokens']['common-round-border'] == '2px'
        assert skins.skin_asset_path('theirs', 'skin.css')[0] == str(package_dir / 'theirs')

        # What it says is checked like any skin's, and a mistake there is the skin's mistake
        write_skin(str(datastore_path), 'theirs', 'id: theirs\nname: My own\nskin_format: 1\ntokens:\n  not-a-variable: 1px\n')
        with pytest.raises(skins.SkinError):
            skins.load_skin('theirs')

        # With no package behind it a datastore file is a skin of its own, and brings no stylesheet
        write_skin(str(datastore_path), 'mine', MINIMAL + 'stylesheet: skin.css\n')
        with pytest.raises(skins.SkinError):
            skins.load_skin('mine')
    finally:
        pluggy_interface.plugin_manager.unregister(plugin)


def test_css_follows_the_three_darkmode_states(tmp_path):
    write_skin(tmp_path, 'mine', MINIMAL + (
        'tokens:\n  common-round-border: 12px\n'
        'light:\n  color-text: "#111"\n'
        'dark:\n  color-text: "#EEE"\n  color-sidebar-shadow: "6px 0 28px rgba(0, 0, 0, 0.45)"\n'
        '  color-link: var(--color-text)\n'
    ))
    css = skins.skin_css(skins.load_skin('mine'))

    assert 'html[data-skin="mine"]{--common-round-border:12px}' in css
    assert 'html[data-skin="mine"][data-darkmode="false"]{--color-text:#111}' in css
    assert '@media not all and (prefers-color-scheme:dark){html[data-skin="mine"][data-darkmode="auto"]{--color-text:#111}}' in css
    assert 'html[data-skin="mine"][data-darkmode="true"]{--color-text:#EEE;' in css
    assert '--color-sidebar-shadow:6px 0 28px rgba(0, 0, 0, 0.45)' in css
    assert '--color-link:var(--color-text)' in css


@pytest.mark.parametrize('value', [
    'url(https://evil.example/x.png)',
    'red; background: url(//evil.example)',
    '#fff} body{display:none',
    'expression(alert(1))',
    '"Comic Sans MS"',
    'var(--not-one-of-ours)',
    'var(--color-text, url(//evil.example))',
    '</style><script>alert(1)</script>',
    '#12345',
    'rgb(1, 2)',
])
def test_values_that_are_not_a_colour_or_size_are_refused(tmp_path, value):
    write_skin(tmp_path, 'mine', MINIMAL + f"light:\n  color-text: '{value}'\n")
    with pytest.raises(skins.SkinError):
        skins.load_skin('mine')


@pytest.mark.parametrize('body, why', [
    (MINIMAL + 'light:\n  not-a-variable-of-ours: "#fff"\n', "not a variable"),
    (MINIMAL + 'light:\n  color-text: #fff\n', "needs quotes"),
    (MINIMAL + 'templates:\n  login: "<b>hi</b>"\n', "templates: Extra inputs are not permitted"),
    ('id: mine\nname: Mine\nskin_format: 2\n', "skin_format"),
    ('id: other\nname: Mine\nskin_format: 1\n', "does not match the file name"),
    ('name: Mine\nskin_format: 1\n', "id: Field required"),
    ('- just\n- a list\n', "skin: Input should be"),
    (MINIMAL + 'light:\n  color-text: [1, 2]\n', "light.color-text"),
    (MINIMAL + 'light:\n  color-text: true\n', "light.color-text"),
    (MINIMAL + 'light:\n  Color_Text: "#fff"\n', "light.Color_Text"),
    (MINIMAL + 'homepage: "javascript:alert(1)"\n', "homepage"),
    ('id: mine\nname: Mine\nskin_format: true\n', "skin_format"),
    (MINIMAL + 'light:\n  color-text: "' + '0' * 121 + '"\n', "is not a colour"),
    ('id: mine\nname: !!python/object/apply:os.system ["true"]\nskin_format: 1\n', "not readable as YAML"),
    ('id: [unclosed\n', "not readable as YAML"),
])
def test_files_that_are_not_a_skin_are_refused(tmp_path, body, why):
    write_skin(tmp_path, 'mine', body)
    with pytest.raises(skins.SkinError, match=why):
        skins.load_skin('mine')
    # ...and such a file is simply not offered
    assert 'mine' not in dict(skins.available_skins())


@pytest.mark.parametrize('skin_id', ['../secret', 'Mine', 'mine.yml', '', None, 'a/b', 'x' * 41, 'evil" onload="alert(1)'])
def test_a_bad_id_never_becomes_a_path(tmp_path, skin_id):
    write_skin(tmp_path, 'mine', MINIMAL)
    assert skins.skin_path(skin_id) is None
    assert skins.skin_etag(skin_id) is None
    with pytest.raises(skins.SkinError):
        skins.load_skin(skin_id)


def test_too_large_a_file_is_refused(tmp_path):
    write_skin(tmp_path, 'mine', MINIMAL + '#' * (skins.MAX_SKIN_BYTES + 1))
    with pytest.raises(skins.SkinError, match='larger than'):
        skins.load_skin('mine')


def test_etag_changes_with_the_file(tmp_path):
    write_skin(tmp_path, 'mine', MINIMAL)
    before = skins.skin_etag('mine')
    write_skin(tmp_path, 'mine', MINIMAL + 'description: changed\n')
    assert skins.skin_etag('mine') != before


FONT_SKIN = MINIMAL + (
    'fonts:\n'
    '  - family: Reading\n    file: reading.woff2\n    weight: "200 800"\n'
    '  - family: Reading\n    file: reading-italic.woff\n    style: italic\n'
    'tokens:\n  font-family-base: "Reading, \'Old Style\', Georgia, serif"\n'
)


def write_font(tmp_path, name, data=b'wOF2 not really a font'):
    os.makedirs(tmp_path / 'skins' / 'mine', exist_ok=True)
    (tmp_path / 'skins' / 'mine' / name).write_bytes(data)


def test_a_skin_brings_its_own_fonts(tmp_path):
    write_skin(str(tmp_path), 'mine', FONT_SKIN)
    write_font(tmp_path, 'reading.woff2')
    css = skins.skin_css(skins.load_skin('mine'))

    assert ('@font-face{font-family:"Reading";src:url("../../static/skinasset/mine/reading.woff2") format("woff2");'
            'font-weight:200 800;font-style:normal;font-display:swap}') in css
    assert 'url("../../static/skinasset/mine/reading-italic.woff") format("woff");font-weight:400;font-style:italic' in css
    assert """--font-family-base:Reading, 'Old Style', Georgia, serif""" in css

    directory, name, mimetype = skins.skin_asset_path('mine', 'reading.woff2')
    assert (directory, name, mimetype) == (os.path.realpath(tmp_path / 'skins' / 'mine'), 'reading.woff2', 'font/woff2')
    assert skins.skin_asset_etag('mine', 'reading.woff2')


@pytest.mark.parametrize("value", [
    'url(https://elsewhere/x.woff2)',
    'Reading; background: url(x)',
    'Reading}html{display:none',
    '"Reading\\", x',
    'expression(alert(1))',
    '#ffffff',
    'var(--font-family-mono)',
    ', '.join(['Reading'] * 13),
])
def test_font_variables_take_font_names_only(tmp_path, value):
    import json
    write_skin(str(tmp_path), 'mine', MINIMAL + 'tokens:\n  font-family-base: ' + json.dumps(value) + '\n')
    with pytest.raises(skins.SkinError, match="not a list of font names"):
        skins.load_skin('mine')


def test_font_names_are_not_taken_by_other_variables(tmp_path):
    write_skin(str(tmp_path), 'mine', MINIMAL + 'tokens:\n  color-text: "Georgia, serif"\n')
    with pytest.raises(skins.SkinError, match="is not a colour"):
        skins.load_skin('mine')


@pytest.mark.parametrize("font", [
    'family: Reading\n    file: ../reading.woff2',
    'family: Reading\n    file: sub/reading.woff2',
    'family: Reading\n    file: reading.svg',
    'family: Reading\n    file: reading.woff2.js',
    'family: Reading\n    file: .reading.woff2',
    'family: Reading\n    file: Reading.WOFF2',
    'family: Reading\n    file: "https://elsewhere/reading.woff2"',
    'family: "Reading\\";}"\n    file: reading.woff2',
    'family: Reading\n    file: reading.woff2\n    weight: "400;color:red"',
    'family: Reading\n    file: reading.woff2\n    weight: 0',
    'family: Reading\n    file: reading.woff2\n    weight: true',
    'family: Reading\n    file: reading.woff2\n    style: oblique',
    'family: Reading\n    file: reading.woff2\n    src: "url(x)"',
    'file: reading.woff2',
])
def test_font_declarations_that_are_refused(tmp_path, font):
    write_skin(str(tmp_path), 'mine', MINIMAL + 'fonts:\n  - ' + font + '\n')
    with pytest.raises(skins.SkinError, match="fonts"):
        skins.load_skin('mine')


@pytest.mark.parametrize("filename", [
    '../mine.yml', '..', '.', '', 'reading.woff2/', '/etc/passwd', '..%2fmine.yml', 'mine.yml', 'secret.woff2',
    'reading.woff2\x00.png', 'READING.woff2', 'reading.woff2 ', 'sub/reading.woff2', '..\\reading.woff2', None,
])
def test_only_a_declared_font_file_is_given_out(tmp_path, filename):
    """secret.woff2 is there and looks like a font, but the skin does not list it."""
    write_skin(str(tmp_path), 'mine', FONT_SKIN)
    write_font(tmp_path, 'reading.woff2')
    write_font(tmp_path, 'secret.woff2')
    (tmp_path / 'skins' / 'mine' / 'sub').mkdir()
    with pytest.raises(skins.SkinError):
        skins.skin_asset_path('mine', filename)


@pytest.mark.parametrize("skin_id", ['..', '../mine', 'mine/..', 'Mine', '', 'nosuch', None])
def test_font_file_of_a_bad_skin_id(tmp_path, skin_id):
    write_skin(str(tmp_path), 'mine', FONT_SKIN)
    write_font(tmp_path, 'reading.woff2')
    assert skins.skin_asset_etag(skin_id, 'reading.woff2') is None
    with pytest.raises(skins.SkinError):
        skins.skin_asset_path(skin_id, 'reading.woff2')


def test_font_file_that_links_out_of_the_skin_folder(tmp_path):
    """A declared name that is a link to a file elsewhere, and a skin folder that is itself a link."""
    write_skin(str(tmp_path), 'mine', FONT_SKIN)
    os.makedirs(tmp_path / 'skins' / 'mine')
    (tmp_path / 'outside.woff2').write_bytes(b'not for you')
    os.symlink(tmp_path / 'outside.woff2', tmp_path / 'skins' / 'mine' / 'reading.woff2')
    assert skins.skin_asset_etag('mine', 'reading.woff2') is None
    with pytest.raises(skins.SkinError):
        skins.skin_asset_path('mine', 'reading.woff2')


def test_font_file_that_is_too_large_or_broken_skin(tmp_path, monkeypatch):
    write_skin(str(tmp_path), 'mine', FONT_SKIN)
    write_font(tmp_path, 'reading.woff2')
    monkeypatch.setattr(skins, 'MAX_ASSET_BYTES', 4)
    with pytest.raises(skins.SkinError, match="larger than"):
        skins.skin_asset_path('mine', 'reading.woff2')

    monkeypatch.setattr(skins, 'MAX_ASSET_BYTES', 1024)
    write_skin(str(tmp_path), 'mine', FONT_SKIN + 'templates: nope\n')
    with pytest.raises(skins.SkinError):
        skins.skin_asset_path('mine', 'reading.woff2')


BRAND_SKIN = MINIMAL + 'brand:\n  name: Acme Monitor\n  logo: logo.svg\n  logo_dark: logo-dark.svg\n  favicon: favicon.png\n'


def test_a_skin_brings_its_own_name_and_images(tmp_path):
    write_skin(str(tmp_path), 'mine', BRAND_SKIN)
    for name in ('logo.svg', 'favicon.png', 'undeclared.svg'):
        write_font(tmp_path, name, b'<svg xmlns="http://www.w3.org/2000/svg"/>')

    assert skins.load_skin('mine')['brand'] == {
        'name': 'Acme Monitor', 'short_name': None, 'logo': 'logo.svg', 'logo_dark': 'logo-dark.svg', 'logo_small': None, 'favicon': 'favicon.png'}
    assert skins.skin_asset_path('mine', 'logo.svg')[2] == 'image/svg+xml'
    assert skins.skin_asset_path('mine', 'favicon.png')[2] == 'image/png'
    # In the folder, an image by its name, but not one the skin lists
    with pytest.raises(skins.SkinError, match="not one of the skin's"):
        skins.skin_asset_path('mine', 'undeclared.svg')
    # The name is text, never a file
    with pytest.raises(skins.SkinError):
        skins.skin_asset_path('mine', 'Acme Monitor')
    # Nothing of a brand ends up in the stylesheet
    assert 'logo' not in skins.skin_css(skins.load_skin('mine'))


@pytest.mark.parametrize("brand", [
    'name: "<script>alert(1)</script>"',
    'name: "Acme & Sons"',
    'short_name: "MUCH TOO LONG"',
    'short_name: "<b>"',
    'name: "' + 'A' * 41 + '"',
    'name: ""',
    'name: "Acme\\u0000"',
    'logo: ../logo.svg',
    'logo: logo.html',
    'logo: logo.svg.html',
    'logo: logo.js',
    'logo: "https://elsewhere/logo.svg"',
    'logo: "data:image/svg+xml,<svg/>"',
    'logo: reading.woff2',
    'favicon: favicon.ico',
    'favicon: sub/favicon.png',
    'link: "https://elsewhere/"',
    'logo: [logo.svg]',
])
def test_brand_declarations_that_are_refused(tmp_path, brand):
    write_skin(str(tmp_path), 'mine', MINIMAL + 'brand:\n  ' + brand + '\n')
    with pytest.raises(skins.SkinError, match="brand"):
        skins.load_skin('mine')


def test_an_image_is_not_taken_as_a_font_and_has_its_own_size_limit(tmp_path, monkeypatch):
    write_skin(str(tmp_path), 'mine', MINIMAL + 'fonts:\n  - family: Reading\n    file: logo.svg\n')
    with pytest.raises(skins.SkinError, match="fonts"):
        skins.load_skin('mine')

    write_skin(str(tmp_path), 'mine', BRAND_SKIN)
    write_font(tmp_path, 'logo.svg', b'<svg/>')
    monkeypatch.setattr(skins, 'MAX_IMAGE_BYTES', 3)
    with pytest.raises(skins.SkinError, match="larger than"):
        skins.skin_asset_path('mine', 'logo.svg')


def test_the_mobile_menu_has_variables_of_its_own(tmp_path):
    """A skin can give the drawer its own surface, text, overlay and count colour."""
    drawer = {'color-background-drawer', 'color-text-drawer', 'color-background-drawer-overlay', 'color-background-drawer-badge'}
    assert drawer <= skins.known_tokens()
    write_skin(str(tmp_path), 'mine', MINIMAL + 'dark:\n' + ''.join(f'  {name}: "rgba(10, 20, 30, 0.5)"\n' for name in sorted(drawer)))
    css = skins.skin_css(skins.load_skin('mine'))
    for name in drawer:
        assert f'--{name}:rgba(10, 20, 30, 0.5)' in css


# What the default look's own file (default.yml) says: every switch, off but for the watch list's Status column.
# A skin's switches go on top of it
DEFAULT_SWITCHES = dict({name: False for name in skins.LAYOUT_SWITCHES}, watchlist_status_column=True)


def test_layout_switches(tmp_path):
    """A switch the app knows is kept, one it does not know is dropped and the skin still loads."""
    write_skin(tmp_path, 'mine', 'id: mine\nname: Mine\nskin_format: 1\nlayout:\n  button_icons: true\n  from_a_later_version: sideways\n')
    assert skins.load_skin('mine')['layout'] == {'button_icons': True}
    assert skins.skin_layout('mine') == dict(DEFAULT_SWITCHES, button_icons=True)

    # No layout at all is the default look's switches
    write_skin(tmp_path, 'plain', 'id: plain\nname: Plain\nskin_format: 1\n')
    assert skins.load_skin('plain')['layout'] == {}
    assert skins.skin_layout('plain') == DEFAULT_SWITCHES
    assert skins.skin_layout('no-such-skin') == DEFAULT_SWITCHES
    assert skins.skin_layout('') == DEFAULT_SWITCHES
    assert skins.skin_layout() == DEFAULT_SWITCHES
    assert skins.skin_layout('../../etc/passwd') == DEFAULT_SWITCHES


@pytest.mark.parametrize("layout", [
    'layout:\n  watchlist_status_column: "yes"\n',
    'layout:\n  watchlist_status_column: 1\n',
    'layout:\n  watchlist_status_column: <b>on</b>\n',
    'layout:\n  "<script>": true\n',
    'layout:\n  Watchlist-Status: true\n',
    'layout:\n  1: true\n',
    'layout: true\n',
    'layout:\n  - watchlist_status_column\n',
    'layout:\n' + ''.join(f'  switch_{n}: true\n' for n in range(33)),
])
def test_layout_declarations_that_are_refused(tmp_path, layout):
    write_skin(tmp_path, 'mine', 'id: mine\nname: Mine\nskin_format: 1\n' + layout)
    with pytest.raises(skins.SkinError):
        skins.load_skin('mine')
    # Refused as a whole: it changes no switch
    assert skins.skin_layout('mine') == DEFAULT_SWITCHES


def test_default_looks_file_is_not_a_skin_to_pick_and_the_datastore_copy_wins(tmp_path):
    """default.yml ships with the app, one in the datastore is laid over it, and neither is listed."""
    shipped = os.path.join(os.path.dirname(skins.__file__), 'default.yml')
    assert skins.skin_path('default') == shipped
    assert skins.load_skin('default')['layout'] == DEFAULT_SWITCHES
    assert 'default' not in dict(skins.available_skins())

    write_skin(tmp_path, 'default', 'id: default\nname: Default\nskin_format: 1\nlayout:\n  button_icons: true\n')
    # Only what it names changes
    assert skins.skin_path('default') == shipped
    assert skins.skin_layout() == dict(DEFAULT_SWITCHES, button_icons=True)
    assert 'default' not in dict(skins.available_skins())
    # A selected skin starts from it
    write_skin(tmp_path, 'mine', 'id: mine\nname: Mine\nskin_format: 1\nlayout:\n  watchlist_status_column: false\n')
    assert skins.skin_layout('mine') == dict(DEFAULT_SWITCHES, button_icons=True, watchlist_status_column=False)
    # ... and an install can take the Status column away for itself without a skin
    write_skin(tmp_path, 'default', 'id: default\nname: Default\nskin_format: 1\nlayout:\n  watchlist_status_column: false\n')
    assert skins.skin_layout() == dict(DEFAULT_SWITCHES, watchlist_status_column=False)


def test_layout_follows_the_file(tmp_path):
    """The kept answer is dropped when the file changes."""
    write_skin(tmp_path, 'mine', 'id: mine\nname: Mine\nskin_format: 1\nlayout:\n  watchlist_status_column: false\n')
    assert skins.skin_layout('mine') == dict(DEFAULT_SWITCHES, watchlist_status_column=False)
    write_skin(tmp_path, 'mine', 'id: mine\nname: Mine\nskin_format: 1\nlayout:\n  watchlist_status_column: true\n# changed\n')
    assert skins.skin_layout('mine') == DEFAULT_SWITCHES


# A skin's own stylesheet: the one thing a skin brings that we do not write ourselves.

@pytest.fixture
def package_skin(tmp_path):
    """A skin offered by a plugin (a package), with a folder for its files. Yields (directory, write_css)."""
    from changedetectionio import pluggy_interface
    from changedetectionio.plugin_api import hookimpl

    package_dir = tmp_path / 'package'
    (package_dir / 'theirs').mkdir(parents=True)
    (package_dir / 'theirs.yml').write_text('id: theirs\nname: Theirs\nskin_format: 1\nstylesheet: skin.css\n')

    class SkinPlugin:
        @hookimpl
        def register_skins(self):
            return str(package_dir)

    plugin = SkinPlugin()
    pluggy_interface.plugin_manager.register(plugin)

    def write_css(data, name='skin.css'):
        with open(package_dir / 'theirs' / name, 'wb') as f:
            f.write(data if isinstance(data, bytes) else data.encode('utf-8'))

    try:
        yield package_dir, write_css
    finally:
        pluggy_interface.plugin_manager.unregister(plugin)


GOOD_CSS = (
    '@charset "UTF-8";\n'
    '/* Tabs */\n'
    'html[data-skin="theirs"] .tabs ul li { border: 1px solid var(--color-border-panel); }\n'
    '@media (min-width: 760px) { .watch-title::before { content: "•"; } }\n'
    '.logo { background: url("data:image/svg+xml;utf8,%3Csvg xmlns=\'http://www.w3.org/2000/svg\'/%3E"); }\n'
    '.dot { background-image: url(data:image/png;base64,iVBORw0KGgo=); }\n'
)


def test_a_package_skin_brings_a_stylesheet(package_skin):
    package_dir, write_css = package_skin
    # Declared, but the file is not there yet
    assert skins.skin_asset_etag('theirs', 'skin.css') is None

    write_css(GOOD_CSS)
    directory, name, mimetype = skins.skin_asset_path('theirs', 'skin.css')
    assert (directory, name, mimetype) == (str(package_dir / 'theirs'), 'skin.css', 'text/css')
    # Only the one it declares
    write_css(GOOD_CSS, name='other.css')
    with pytest.raises(skins.SkinError):
        skins.skin_asset_path('theirs', 'other.css')


def test_a_datastore_skin_may_not_bring_a_stylesheet(tmp_path):
    """Anyone who can write a file into the datastore can add a skin there, so those stay data only."""
    write_skin(tmp_path, 'mine', MINIMAL + 'stylesheet: skin.css\n')
    os.makedirs(tmp_path / 'skins' / 'mine')
    (tmp_path / 'skins' / 'mine' / 'skin.css').write_text('body { margin: 0; }\n')

    with pytest.raises(skins.SkinError, match='only a skin from an installed package'):
        skins.load_skin('mine')
    with pytest.raises(skins.SkinError):
        skins.skin_asset_path('mine', 'skin.css')
    assert 'mine' not in dict(skins.available_skins())


@pytest.mark.parametrize('name', ['../skin.css', 'skin.scss', 'skin.css.map', '.skin.css', 'a/b.css', 'skin.CSS', 'skin.html', ''])
def test_stylesheet_name_is_one_plain_css_name(package_skin, name):
    package_dir, write_css = package_skin
    (package_dir / 'theirs.yml').write_text(f'id: theirs\nname: Theirs\nskin_format: 1\nstylesheet: "{name}"\n')
    with pytest.raises(skins.SkinError):
        skins.load_skin('theirs')


def test_stylesheet_link_out_of_the_skins_folder_is_not_followed(package_skin, tmp_path):
    package_dir, write_css = package_skin
    outside = tmp_path / 'elsewhere.css'
    outside.write_text('body { margin: 0; }\n')
    os.symlink(outside, package_dir / 'theirs' / 'skin.css')
    assert skins.skin_asset_etag('theirs', 'skin.css') is None
    with pytest.raises(skins.SkinError):
        skins.skin_asset_path('theirs', 'skin.css')


@pytest.mark.parametrize('css', [
    # An address to fetch: a stylesheet can read the page and report it this way
    'input[value^="a"] { background: url(https://evil.example/a); }',
    'body { background: url("//evil.example/x.png"); }',
    'body { background: URL( /static/x.png ); }',
    'body { background: url(../skinasset/theirs/x.png); }',
    'body { background: url(data:text/html,hello); }',
    'body { background: image-set("https://evil.example/x.png" 1x); }',
    '@import "https://evil.example/x.css";',
    '@IMPORT url(x.css);',
    '@font-face { font-family: X; src: "https://evil.example/x.woff2"; }',
    # CSS escapes spell url( without saying it
    'body { background: \\75rl(https://evil.example/x); }',
    'body::after { content: "\\201C"; }',
    # Not CSS
    '</style><script>alert(1)</script>',
    '<!DOCTYPE html><html></html>',
    '<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>',
    'body { width: expression(alert(1)); }',
    'body { behavior: url(x.htc); }',
    'a { background: url(javascript:alert(1)); }',
    'body { margin: 0; }\x00',
])
def test_stylesheet_content_that_is_refused(package_skin, css):
    package_dir, write_css = package_skin
    write_css(css)
    with pytest.raises(skins.SkinError):
        skins.skin_asset_path('theirs', 'skin.css')


@pytest.mark.parametrize('data', [
    b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR' + b'\x00' * 64,
    b'PK\x03\x04' + b'\x00' * 64,
    b'%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<</Type/Catalog>>\nendobj\n',
    b'\x7fELF' + b'\x00' * 64,
    b'GIF89a' + b'\x00' * 64,
    b'body { margin: 0; } \xff\xfe',
])
def test_a_file_that_is_not_text_by_its_content_is_refused(package_skin, data):
    """Whatever the name says: the content decides."""
    package_dir, write_css = package_skin
    write_css(data)
    with pytest.raises(skins.SkinError):
        skins.skin_asset_path('theirs', 'skin.css')


def test_stylesheet_larger_than_the_limit_is_refused(package_skin):
    package_dir, write_css = package_skin
    write_css('/* padding */\n' + 'body { margin: 0; }\n' * (skins.MAX_STYLESHEET_BYTES // 20 + 1))
    with pytest.raises(skins.SkinError, match='larger than'):
        skins.skin_asset_path('theirs', 'skin.css')


def test_stylesheet_is_checked_once_for_each_state_of_the_file(package_skin, monkeypatch):
    package_dir, write_css = package_skin
    write_css(GOOD_CSS)
    calls = []
    real = skins.check_stylesheet
    monkeypatch.setattr(skins, 'check_stylesheet', lambda *a, **k: calls.append(1) or real(*a, **k))
    skins._stylesheet_error.cache_clear()

    for _ in range(5):
        skins.skin_asset_path('theirs', 'skin.css')
    assert len(calls) == 1
    # A changed file is read and checked again
    write_css(GOOD_CSS + 'body { margin: 0; }\n')
    skins.skin_asset_path('theirs', 'skin.css')
    assert len(calls) == 2

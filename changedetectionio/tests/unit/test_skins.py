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


def test_skins_from_a_plugin_and_the_datastore_wins(tmp_path, monkeypatch):
    """A package offers skins with the register_skins hook, a datastore file of the same id replaces it."""
    from changedetectionio import pluggy_interface
    from changedetectionio.plugin_api import hookimpl

    package_dir = tmp_path / 'package'
    package_dir.mkdir()
    (package_dir / 'theirs.yml').write_text('id: theirs\nname: From a package\nskin_format: 1\n')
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
        write_skin(str(datastore_path), 'theirs', 'id: theirs\nname: My own\nskin_format: 1\n')
        assert skins.available_skins() == [('theirs', 'My own')]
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


def test_layout_switches(tmp_path):
    """A switch the app knows is kept, one it does not know is dropped and the skin still loads."""
    write_skin(tmp_path, 'mine', 'id: mine\nname: Mine\nskin_format: 1\nlayout:\n  watchlist_status_column: true\n  from_a_later_version: sideways\n')
    assert skins.load_skin('mine')['layout'] == {'watchlist_status_column': True}
    assert skins.skin_layout('mine') == {'watchlist_status_column': True}

    # No layout at all is no switches
    write_skin(tmp_path, 'plain', 'id: plain\nname: Plain\nskin_format: 1\n')
    assert skins.load_skin('plain')['layout'] == {}
    assert skins.skin_layout('plain') == {}
    assert skins.skin_layout('no-such-skin') == {}
    assert skins.skin_layout('') == {}
    assert skins.skin_layout('../../etc/passwd') == {}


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
    # Refused as a whole: it switches nothing on
    assert skins.skin_layout('mine') == {}


def test_layout_follows_the_file(tmp_path):
    """The kept answer is dropped when the file changes."""
    write_skin(tmp_path, 'mine', 'id: mine\nname: Mine\nskin_format: 1\nlayout:\n  watchlist_status_column: true\n')
    assert skins.skin_layout('mine') == {'watchlist_status_column': True}
    write_skin(tmp_path, 'mine', 'id: mine\nname: Mine\nskin_format: 1\nlayout:\n  watchlist_status_column: false\n# changed\n')
    assert skins.skin_layout('mine') == {'watchlist_status_column': False}

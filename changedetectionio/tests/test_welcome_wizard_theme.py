#!/usr/bin/env python3
"""The welcome pages' theme step, and the picture a skin declares for it (`screenshot:`)"""

import os

import pytest
from flask import url_for

from changedetectionio import skins, welcome_wizard

# The smallest PNG there is (1x1)
PNG = bytes.fromhex(
    '89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489'
    '0000000d49444154789c6360000002000001e221bc330000000049454e44ae426082'
)


@pytest.fixture
def two_skins(datastore_path, monkeypatch):
    """'pictured' declares a screenshot and has the file, 'plain' declares none. Only these two, whatever
    package happens to be installed here."""
    directory = os.path.join(datastore_path, 'skins')
    os.makedirs(os.path.join(directory, 'pictured'), exist_ok=True)
    with open(os.path.join(directory, 'pictured.yml'), 'w') as f:
        f.write('id: pictured\nname: Pictured\nskin_format: 1\nscreenshot: shot.png\nshort_description: A few words of its own\n')
    with open(os.path.join(directory, 'pictured', 'shot.png'), 'wb') as f:
        f.write(PNG)
    # In the folder, but not declared
    with open(os.path.join(directory, 'pictured', 'other.png'), 'wb') as f:
        f.write(PNG)
    with open(os.path.join(directory, 'plain.yml'), 'w') as f:
        f.write('id: plain\nname: Plain\nskin_format: 1\n')
    skins.use_datastore(datastore_path)
    monkeypatch.setattr(skins, 'available_skins', lambda: [('pictured', 'Pictured'), ('plain', 'Plain')])
    yield
    for name in ('pictured/shot.png', 'pictured/other.png', 'pictured.yml', 'plain.yml'):
        os.unlink(os.path.join(directory, name))
    os.rmdir(os.path.join(directory, 'pictured'))


def _pending_with_password(live_server):
    application = live_server.app.config['DATASTORE'].data['settings']['application']
    application[welcome_wizard.PENDING_KEY] = True
    application['password'] = 'set'
    live_server.app.config['LOGIN_DISABLED'] = True
    return application


def _done(live_server, application):
    live_server.app.config['LOGIN_DISABLED'] = False
    application.pop('password', None)
    application.pop(welcome_wizard.PENDING_KEY, None)
    application.get('ui', {}).pop('skin', None)


def test_a_skins_screenshot(client, live_server, measure_memory_usage, datastore_path, two_skins):
    assert skins.skin_screenshot('pictured')['file'] == 'shot.png'
    assert skins.skin_screenshot('plain') is None
    assert skins.skin_screenshot('no-such-skin') is None

    res = client.get(url_for('skin_asset', skin_id='pictured', filename='shot.png'))
    assert res.status_code == 200 and res.mimetype == 'image/png' and res.data == PNG
    # Only the one it declares
    assert client.get(url_for('skin_asset', skin_id='pictured', filename='other.png')).status_code == 404

    # The default look declares one too, and it is shipped
    default = skins.skin_screenshot(skins.DEFAULT_SKIN_ID)
    assert default and default['file'] == 'screenshot.png'
    res = client.get(url_for('skin_asset', skin_id=skins.DEFAULT_SKIN_ID, filename=default['file']))
    assert res.status_code == 200 and res.mimetype == 'image/png'
    assert len(res.data) < skins.MAX_IMAGE_BYTES

    # Not a picture's name, or a declared one that is not there: the skin is refused or has none
    with open(os.path.join(datastore_path, 'skins', 'plain.yml'), 'w') as f:
        f.write('id: plain\nname: Plain\nskin_format: 1\nscreenshot: ../secret.png\n')
    with pytest.raises(skins.SkinError):
        skins.load_skin('plain')
    with open(os.path.join(datastore_path, 'skins', 'plain.yml'), 'w') as f:
        f.write('id: plain\nname: Plain\nskin_format: 1\nscreenshot: missing.png\n')
    assert skins.skin_screenshot('plain') is None


def test_theme_step(client, live_server, measure_memory_usage, datastore_path, two_skins):
    application = _pending_with_password(live_server)
    try:
        # In its place, after the password
        res = client.post(url_for("welcome_wizard.step", step='password'))
        assert res.status_code == 302 and res.location.endswith(url_for("welcome_wizard.step", step='theme'))

        res = client.get(url_for("welcome_wizard.step", step='theme'))
        assert res.status_code == 200
        html = res.data.decode()
        # The default look first and chosen, then the installed ones; a picture where there is one
        assert html.index('value=""') < html.index('value="pictured"') < html.index('value="plain"')
        assert 'value="" checked' in html
        assert url_for('skin_asset', skin_id='pictured', filename='shot.png') in html
        assert url_for('skin_asset', skin_id=skins.DEFAULT_SKIN_ID, filename='screenshot.png') in html
        assert html.count('<img ') == 2 and html.count('setup-theme-nopicture') == 1
        # What the page loads to wear a skin when it is picked: each skin's own, none for the default look
        assert html.count('data-css="') == 2
        assert 'data-css="' + url_for('skin_css', skin_id='pictured') in html
        assert 'https://changedetection.io/themes' in html
        # A few words under each that has them: the default look's and the skin's own
        assert 'Fresh and modern' in html and 'A few words of its own' in html
        assert html.count('setup-theme-description') == 2

        # One that is not installed is not saved
        res = client.post(url_for("welcome_wizard.step", step='theme'), data={'skin': 'made-up'})
        assert res.status_code == 302
        assert not application.get('ui', {}).get('skin')

        res = client.post(url_for("welcome_wizard.step", step='theme'), data={'skin': 'pictured'})
        assert res.status_code == 302 and res.location.endswith(url_for("welcome_wizard.step", step='timezone'))
        assert application['ui']['skin'] == 'pictured'
        # The pages that follow wear it, and coming back shows it chosen
        assert b'data-skin="pictured"' in client.get(url_for("welcome_wizard.step", step='timezone')).data
        assert 'value="pictured" checked' in client.get(url_for("welcome_wizard.step", step='theme')).data.decode()

        # And back to the default look
        client.post(url_for("welcome_wizard.step", step='theme'), data={'skin': ''})
        assert application['ui']['skin'] == ''
    finally:
        _done(live_server, application)


def test_no_theme_step_without_a_skin(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    monkeypatch.setattr(skins, 'available_skins', lambda: [])
    application = _pending_with_password(live_server)
    try:
        res = client.post(url_for("welcome_wizard.step", step='password'))
        assert res.location.endswith(url_for("welcome_wizard.step", step='timezone'))
        res = client.get(url_for("welcome_wizard.step", step='theme'))
        assert res.status_code == 302 and res.location.endswith(url_for("welcome_wizard.step", step='welcome'))
    finally:
        _done(live_server, application)

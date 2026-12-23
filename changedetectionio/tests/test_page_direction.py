"""The dir attribute of the page: from the language (Settings > UI "Text direction" on Auto), or said
outright there, or by ?dir= for one page."""
import pytest
from flask import url_for


def _page_dir(client, **args):
    res = client.get(url_for("watchlist.index", **args))
    assert res.status_code == 200
    html = res.data.decode()
    tag = html[html.index('<html'):html.index('>', html.index('<html'))]
    assert tag.count(' dir="') == 1
    return 'rtl' if ' dir="rtl"' in tag else 'ltr' if ' dir="ltr"' in tag else tag


@pytest.mark.parametrize("locale, expected", [
    ('en_US', 'ltr'), ('de', 'ltr'), ('zh_Hant_TW', 'ltr'), ('ja', 'ltr'),
    ('ar', 'rtl'), ('he', 'rtl'), ('fa', 'rtl'), ('ur', 'rtl'),
])
def test_direction_follows_the_language(client, live_server, measure_memory_usage, datastore_path, locale, expected):
    with client.session_transaction() as session:
        session['locale'] = locale
    assert _page_dir(client) == expected


def test_direction_of_something_that_is_not_a_locale(client, live_server, measure_memory_usage, datastore_path):
    from changedetectionio.flask_app import page_direction
    with live_server.app.test_request_context('/'):
        assert page_direction('not-a-locale') == 'ltr'
        assert page_direction('xx_YY') == 'ltr'
        assert page_direction('ar') == 'rtl'


def test_direction_setting_and_address(client, live_server, measure_memory_usage, datastore_path):
    ui = live_server.app.config['DATASTORE'].data['settings']['application']['ui']
    assert ui.get('text_direction') == 'auto', "new installs follow the language"

    try:
        # English: left-to-right, unless said otherwise
        assert _page_dir(client) == 'ltr'
        ui['text_direction'] = 'rtl'
        assert _page_dir(client) == 'rtl'
        ui['text_direction'] = 'ltr'
        assert _page_dir(client) == 'ltr'

        # A right-to-left language, with the setting saying no
        with client.session_transaction() as session:
            session['locale'] = 'ar'
        assert _page_dir(client) == 'ltr'
        ui['text_direction'] = 'auto'
        assert _page_dir(client) == 'rtl'

        # ?dir= is for that page only, and is one of the two words or nothing
        assert _page_dir(client, dir='ltr') == 'ltr'
        assert _page_dir(client) == 'rtl'
        ui['text_direction'] = 'ltr'
        assert _page_dir(client, dir='rtl') == 'rtl'
        assert _page_dir(client, dir='"><script>') == 'ltr'
        assert _page_dir(client, dir='auto') == 'ltr'

        # An install from before the setting has no value for it: the same as Auto
        del ui['text_direction']
        assert _page_dir(client) == 'rtl'
    finally:
        ui['text_direction'] = 'auto'


def test_direction_is_saved_from_settings(client, live_server, measure_memory_usage, datastore_path):
    datastore = live_server.app.config['DATASTORE']
    try:
        res = client.post(
            url_for("settings.settings_page"),
            data={
                "application-ui-text_direction": "rtl",
                "application-empty_pages_are_a_change": "",
                "requests-time_between_check-minutes": 180,
                "application-fetch_backend": "html_requests",
            },
            follow_redirects=True,
        )
        assert b'Settings updated' in res.data
        assert datastore.data['settings']['application']['ui']['text_direction'] == 'rtl'
        assert _page_dir(client) == 'rtl'
        assert b'Text direction' in client.get(url_for("settings.settings_page")).data
    finally:
        datastore.data['settings']['application']['ui']['text_direction'] = 'auto'

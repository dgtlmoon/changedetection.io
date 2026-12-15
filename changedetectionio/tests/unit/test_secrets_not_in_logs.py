"""Passwords and access tokens stay out of the log output.

Notification URLs carry their own credentials and the browser connection URL carries the access
token of the browser service, neither belongs in a log line.
"""

import asyncio

import pytest
from loguru import logger

SECRET = 's3cretPassw0rd-9f1c'


@pytest.fixture
def log_lines():
    lines = []
    sink = logger.add(lambda message: lines.append(str(message)), level='TRACE')
    yield lines
    logger.remove(sink)


@pytest.mark.parametrize('url', [
    f'mailto://someuser:{SECRET}@example.com?to=someone@example.com',
    f'post://someuser:{SECRET}@example.com/notify',
    f'json://someuser:{SECRET}@example.com/notify',
])
def test_notification_url_is_masked(url):
    from changedetectionio.notification.masking import mask_notification_url

    masked = mask_notification_url(url)
    assert SECRET not in masked
    # Still says where it goes
    assert masked.startswith(url.split('://')[0] + '://') and 'example.com' in masked


@pytest.mark.parametrize('url', [
    f'jsons://example.com/notify?+Authorization=Bearer%20{SECRET}',
    f'json://example.com/notify?+X-Api-Key={SECRET}&format=html',
    f'forms://example.com/notify?:token={SECRET}',
    f'xmls://example.com/notify?-key={SECRET}&+X-Token={SECRET}',
])
def test_notification_url_headers_and_fields_are_masked(url):
    """GHSA-2ghj-x7jq-hjr2: what a URL sends along (a header, a field of the payload, a parameter) stays as it is
    in Apprise's privacy form of the URL. Its name is kept, what it is set to is not shown."""
    from changedetectionio.notification.masking import mask_notification_url

    masked = mask_notification_url(url)
    assert SECRET not in masked
    assert 'example.com' in masked and '=****' in masked
    # Apprise's own options are no secret and stay readable
    if 'format=html' in url:
        assert 'format=html' in masked


def test_notification_url_that_cannot_be_read_is_masked_whole():
    from changedetectionio.notification.masking import mask_notification_url

    assert mask_notification_url(f'nosuchservice://{SECRET}/path') == 'nosuchservice://****'
    assert mask_notification_url(SECRET) == '****'


def test_notification_url_for_logs_is_scheme_and_host_only():
    from changedetectionio.notification.masking import notification_url_for_logs

    assert notification_url_for_logs(f'mailto://someuser:{SECRET}@example.com?to=someone@example.com') == 'mailto://example.com/****'
    assert notification_url_for_logs(f'post://example.com/hook/{SECRET}?token={SECRET}') == 'post://example.com/****'
    assert notification_url_for_logs('null://just-a-test') == 'null://just-a-test/****'
    assert notification_url_for_logs(SECRET) == '****'


def test_naming_a_notification_url_in_the_logs_does_not_ask_apprise(monkeypatch):
    """Apprise logs a warning for a URL it has no service for, and a warning while a notification is
    being processed is taken for a failed send (the RSS feed renders through null://)"""
    import apprise
    from changedetectionio.notification.masking import notification_url_for_logs

    def not_expected(*args, **kwargs):
        raise AssertionError("Apprise was asked about the URL")

    monkeypatch.setattr(apprise.Apprise, 'instantiate', staticmethod(not_expected))
    assert notification_url_for_logs('null://just-sending-a-null-test-for-the-render-in-RSS')


def test_browser_address_for_logs_drops_the_token_and_proxy():
    from changedetectionio.content_fetchers.base import browser_address_for_logs

    url = f'ws://browser.example:3000/?token={SECRET}&stealth=1&--proxy-server=http://proxy.example:8080'
    assert browser_address_for_logs(url) == 'ws://browser.example:3000'
    assert browser_address_for_logs('wss://browser.example') == 'wss://browser.example'


def test_puppeteer_connect_does_not_log_the_browser_token(log_lines):
    from changedetectionio.content_fetchers.exceptions import BrowserConnectError
    from changedetectionio.content_fetchers.puppeteer import fetcher

    # Nothing listens there, the connection is refused straight away
    browser = fetcher(custom_browser_connection_url=f'ws://127.0.0.1:1/?token={SECRET}')
    with pytest.raises(BrowserConnectError) as error:
        asyncio.run(browser.run(url='http://127.0.0.1:1/', watch_uuid='secret-test', fetch_favicon=False,
                                current_include_filters=None, request_headers={}, request_method='GET', timeout=5))

    assert any('Connecting to browser at ws://127.0.0.1:1' in line for line in log_lines)
    assert not [line for line in log_lines if SECRET in line], "The browser token was logged"
    assert SECRET not in str(error.value.msg)


# (notification URL, what must not be in the sender's log of it, what still is)
_SENDER_LOG_CASES = [
    ('json://someuser:PASSs3cret@127.0.0.1:9/hook?+X-Api-Key=HDRs3cret', ['PASSs3cret', 'HDRs3cret'], ['127.0.0.1', 'JSON POST URL']),
    ('post://someuser:PASSs3cret@127.0.0.1:9/PATHs3cret?token=QRYs3cret&+X-Api-Key=HDRs3cret',
     ['someuser', 'PASSs3cret', 'PATHs3cret', 'QRYs3cret', 'HDRs3cret'], ['127.0.0.1']),
    ('discord://1234567890/TOKENs3cret_abcdefghijklmnopqrstuvwxyz', ['1234567890', 'TOKENs3cret'], ['Discord']),
    ('tgram://123456789:TOKENs3cretabcdefghijklmnopqrstuvwxyz1234/12345/', ['TOKENs3cret', '123456789'], ['Telegram']),
    ('slack://TAs3cretAA/BBs3cretB/CCs3cretcccccccccccccccc/#general', ['TAs3cretAA', 'BBs3cretB', 'CCs3cretc'], ['Slack']),
    ('ntfy://someuser:PASSs3cret@127.0.0.1:9/mytopic', ['PASSs3cret'], ['127.0.0.1']),
    ('gotify://127.0.0.1:9/TOKENs3cretabcdefg', ['TOKENs3cret'], ['Gotify']),
]


@pytest.mark.parametrize('url,secrets,kept', _SENDER_LOG_CASES)
def test_senders_debug_log_is_without_the_notification_urls_secrets(url, secrets, kept, monkeypatch):
    """The sender hides a password where it names the notification URL, not in the address it really posts
    to, the headers or what comes back. What is kept of its log has none of them."""
    import apprise
    import requests
    import smtplib
    import changedetectionio.notification.apprise_plugin.custom_handlers  # noqa: F401
    from changedetectionio.notification.masking import strip_notification_secrets

    # Nothing leaves this machine: the request fails with an error that names where it was going, as a real one does
    def no_network(method=None, url=None, *args, **kwargs):
        raise requests.exceptions.ConnectionError(f"Could not connect to {url or method} {kwargs.get('headers')} {kwargs.get('auth')}")

    monkeypatch.setattr(requests, 'request', no_network)
    monkeypatch.setattr(requests, 'post', lambda url, *a, **k: no_network(url=url, **k))
    monkeypatch.setattr(requests, 'get', lambda url, *a, **k: no_network(url=url, **k))
    monkeypatch.setattr(requests.Session, 'request', lambda self, method, url, *a, **k: no_network(url=url, **k))
    monkeypatch.setattr(smtplib.SMTP, 'connect', lambda *a, **k: (_ for _ in ()).throw(OSError('Connection refused')))
    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'true')

    with apprise.LogCapture(level=apprise.logging.DEBUG) as logs:
        sender = apprise.Apprise(debug=True)
        assert sender.add(url)
        sender.notify(title='A title', body='A body')
        raw = logs.getvalue()

    assert any(secret in raw for secret in secrets), "The sender's own log has the secret in it, or this proves nothing"
    stripped = strip_notification_secrets(raw, [url])
    for secret in secrets:
        assert secret not in stripped
    for word in kept:
        assert word in stripped, "Still a log to read"
    assert ' - DEBUG - ' in stripped


def test_stripping_leaves_ordinary_text_alone():
    from changedetectionio.notification.masking import strip_notification_secrets

    text = "2026-11-30 18:39:18,817 - WARNING - 404 Client Error: Not Found for url: https://example.com/hook?format=html"
    # The options of a notification URL are no secret, and nothing as short as 'no' is ever taken out
    assert strip_notification_secrets(text, ['json://example.com/hook?format=html&image=no']) == text
    assert strip_notification_secrets(text, []) == text
    assert strip_notification_secrets('', ['json://example.com/']) == ''


def test_senders_log_is_trimmed_and_says_so():
    from changedetectionio.notification.masking import trim_sender_log

    assert trim_sender_log('short', 2000) == 'short'
    long_log = ("2026-11-30 18:39:18,647 - DEBUG - Payload: " + 'x' * 3000
                + "\n2026-11-30 18:39:18,817 - WARNING - It did not work\n2026-11-30 18:39:18,818 - DEBUG - send() completed")
    trimmed = trim_sender_log(long_log, 2000)
    assert trimmed.endswith('... (trimmed at 2000 chars)') and len(trimmed) < 2040
    # What failed is told by its last warning, that is never the part left out
    assert trim_sender_log(long_log, 2000, keep_last_problem=True).endswith(' - WARNING - It did not work')

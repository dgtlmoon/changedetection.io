#!/usr/bin/env python3
"""A proxy or a browser that is added in Settings ("Extra Proxies", "Extra Browsers") is somebody's input like a
watch URL is, so it may not be at a private/reserved address unless that is allowed. The operator's own
(proxies.json) always may."""
import json
import os

from flask import url_for

from changedetectionio.processors.base import difference_detection_processor
from .util import delete_all_watches, wait_for_all_checks

PRIVATE_PROXY = 'http://someuser:s3cr3t-pw@127.0.0.1:3128'
PRIVATE_BROWSER = 'ws://127.0.0.1:3000/?token=s3cr3t-token'


def _save_settings(client, **fields):
    data = {"requests-time_between_check-minutes": 180, "application-fetch_backend": "html_requests"}
    data.update(fields)
    return client.post(url_for("settings.settings_page"), data=data, follow_redirects=True).data.decode()


def _proxy_fields(url):
    return {"requests-extra_proxies-0-proxy_name": "mine", "requests-extra_proxies-0-proxy_url": url}


def _browser_fields(url):
    return {"requests-extra_browsers-0-browser_name": "mine", "requests-extra_browsers-0-browser_connection_url": url}


def test_private_proxy_or_browser_is_not_saved(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    datastore = client.application.config.get('DATASTORE')
    requests_settings = datastore.data['settings']['requests']
    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')

    for fields, key, override in ((_proxy_fields(PRIVATE_PROXY), 'extra_proxies', 'ALLOW_PROXIES_IANA_PRIVATE'),
                                  (_browser_fields(PRIVATE_BROWSER), 'extra_browsers', 'ALLOW_BROWSERS_IANA_PRIVATE')):
        page = _save_settings(client, **fields)
        assert 'is at a private or reserved address' in page and f'{override}=true' in page
        assert not [e for e in requests_settings.get(key) or [] if e.get('proxy_url') or e.get('browser_connection_url')]

        # Allowing the other kind does not allow this kind
        other = 'ALLOW_BROWSERS_IANA_PRIVATE' if key == 'extra_proxies' else 'ALLOW_PROXIES_IANA_PRIVATE'
        monkeypatch.setenv(other, 'true')
        assert 'is at a private or reserved address' in _save_settings(client, **fields)
        monkeypatch.delenv(other)

        # Allowed for this kind
        monkeypatch.setenv(override, 'true')
        assert 'is at a private or reserved address' not in _save_settings(client, **fields)
        assert [e for e in requests_settings[key] if e.get('proxy_url') or e.get('browser_connection_url')]
        monkeypatch.delenv(override)

        # Already saved (from before this limit): the settings can still be saved with it there
        page = _save_settings(client, **fields)
        assert 'is at a private or reserved address' not in page and 'Settings updated' in page

    # A public address is fine, without anything being allowed
    assert 'is at a private or reserved address' not in _save_settings(
        client, **_proxy_fields('http://93.184.216.34:3128'), **_browser_fields('ws://93.184.216.34:3000'))

    requests_settings['extra_proxies'] = []
    requests_settings['extra_browsers'] = []


def test_private_proxy_or_browser_from_settings_is_refused_when_used(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    datastore = client.application.config.get('DATASTORE')
    refusal = difference_detection_processor.settings_endpoints_refusal
    # The operator's own, and one that was saved in Settings before this limit
    with open(os.path.join(datastore_path, 'proxies.json'), 'w') as f:
        json.dump({'operators-own': {'label': 'Operators own', 'url': PRIVATE_PROXY}}, f)
    datastore.data['settings']['requests']['extra_proxies'] = [{'proxy_name': 'mine', 'proxy_url': PRIVATE_PROXY}]
    from_settings = next(k for k, p in datastore.proxy_list.items() if p.get('from_settings'))

    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')
    assert refusal(datastore, 'operators-own', None) is None
    assert refusal(datastore, 'no-proxy', None) is None
    reason = refusal(datastore, from_settings, None)
    assert 'This proxy is at a private or reserved address' in reason and 'ALLOW_PROXIES_IANA_PRIVATE=true' in reason
    assert '127.0.0.1' not in reason and 's3cr3t' not in reason, "A proxy URL has its password in it"
    reason = refusal(datastore, None, PRIVATE_BROWSER)
    assert 'This browser is at a private or reserved address' in reason and 'ALLOW_BROWSERS_IANA_PRIVATE=true' in reason
    assert '127.0.0.1' not in reason and 's3cr3t' not in reason

    monkeypatch.setenv('ALLOW_PROXIES_IANA_PRIVATE', 'true')
    assert refusal(datastore, from_settings, None) is None
    assert refusal(datastore, None, PRIVATE_BROWSER), "Proxies only"
    monkeypatch.delenv('ALLOW_PROXIES_IANA_PRIVATE')
    monkeypatch.setenv('ALLOW_BROWSERS_IANA_PRIVATE', 'true')
    assert refusal(datastore, None, PRIVATE_BROWSER) is None
    assert refusal(datastore, from_settings, None), "Browsers only"
    monkeypatch.delenv('ALLOW_BROWSERS_IANA_PRIVATE')

    # A check says so on the watch and fetches nothing. (The watch URL of a test is a local one, which the
    # limit would refuse before it got as far as the proxy.)
    async def url_is_fine(self):
        return None
    monkeypatch.setattr(difference_detection_processor, 'validate_url_is_fetchable', url_is_fine)
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'proxy': from_settings})
    client.get(url_for("ui.form_watch_checknow", uuid=uuid), follow_redirects=True)
    wait_for_all_checks(client)
    watch = datastore.data['watching'][uuid]
    assert 'This proxy is at a private or reserved address' in (watch.get('last_error') or '')
    assert watch.history_n == 0

    os.unlink(os.path.join(datastore_path, 'proxies.json'))
    datastore.data['settings']['requests']['extra_proxies'] = []
    delete_all_watches(client)

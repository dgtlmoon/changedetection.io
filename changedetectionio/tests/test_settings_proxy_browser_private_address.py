#!/usr/bin/env python3
"""A proxy or a browser that is added in Settings (the Proxies and Browsers pages) is somebody's input like a
watch URL is, so it may not be at a private/reserved address unless that is allowed. The operator's own
(proxies.json) always may."""
import json
import os

from flask import url_for

from changedetectionio.processors.base import difference_detection_processor
from .util import delete_all_watches, wait_for_all_checks

PRIVATE_PROXY = 'http://someuser:s3cr3t-pw@127.0.0.1:3128'
PRIVATE_BROWSER = 'ws://127.0.0.1:3000/?token=s3cr3t-token'


def _save_proxies(client, **fields):
    return client.post(url_for("settings.proxies_page"), data=fields, follow_redirects=True).data.decode()


def _proxy_fields(url):
    return {"requests-extra_proxies-0-proxy_name": "mine", "requests-extra_proxies-0-proxy_url": url}


def _add_browser(client, url, label='mine'):
    return client.post(url_for("ui.browser_config.browser_config_add", base_fetcher='html_external_cdp'),
                       data={'label': label, 'connection_url': url}, follow_redirects=True).data.decode()


def _saved_browser(datastore, label='mine'):
    return next((cid for cid, b in datastore.browser_config_store.all().items() if b['label'] == label), None)


def test_private_proxy_is_not_saved(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    datastore = client.application.config.get('DATASTORE')
    requests_settings = datastore.data['settings']['requests']
    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')
    fields = _proxy_fields(PRIVATE_PROXY)

    page = _save_proxies(client, **fields)
    assert 'is at a private or reserved address' in page and 'ALLOW_PROXIES_IANA_PRIVATE=true' in page
    assert not [e for e in requests_settings.get('extra_proxies') or [] if e.get('proxy_url')]

    # Allowing browsers does not allow proxies
    monkeypatch.setenv('ALLOW_BROWSERS_IANA_PRIVATE', 'true')
    assert 'is at a private or reserved address' in _save_proxies(client, **fields)
    monkeypatch.delenv('ALLOW_BROWSERS_IANA_PRIVATE')

    monkeypatch.setenv('ALLOW_PROXIES_IANA_PRIVATE', 'true')
    assert 'is at a private or reserved address' not in _save_proxies(client, **fields)
    assert [e for e in requests_settings['extra_proxies'] if e.get('proxy_url')]
    monkeypatch.delenv('ALLOW_PROXIES_IANA_PRIVATE')

    # Already saved (from before this limit): the page can still be saved with it there, with a warning
    # about it in place of the error on its field
    page = _save_proxies(client, **fields)
    assert 'This proxy is at a private or reserved address' not in page and 'Settings updated' in page
    assert 'The proxy "mine" (added in Settings) is at a private or reserved address' in _warnings_shown(page)[0]

    # A public address is fine, without anything being allowed
    assert 'is at a private or reserved address' not in _save_proxies(client, **_proxy_fields('http://93.184.216.34:3128'))
    requests_settings['extra_proxies'] = []


def test_private_browser_is_not_saved(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    datastore = client.application.config.get('DATASTORE')
    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')

    page = _add_browser(client, PRIVATE_BROWSER)
    assert 'This browser is at a private or reserved address' in page and 'ALLOW_BROWSERS_IANA_PRIVATE=true' in page
    assert not _saved_browser(datastore)

    # Allowing proxies does not allow browsers
    monkeypatch.setenv('ALLOW_PROXIES_IANA_PRIVATE', 'true')
    assert 'This browser is at a private or reserved address' in _add_browser(client, PRIVATE_BROWSER)
    monkeypatch.delenv('ALLOW_PROXIES_IANA_PRIVATE')

    monkeypatch.setenv('ALLOW_BROWSERS_IANA_PRIVATE', 'true')
    assert 'is at a private or reserved address' not in _add_browser(client, PRIVATE_BROWSER)
    browser = _saved_browser(datastore)
    assert browser
    monkeypatch.delenv('ALLOW_BROWSERS_IANA_PRIVATE')

    # Already saved (from before this limit): the rest of it can still be changed, not its address to another private one
    edit_url = url_for("ui.browser_config.browser_config_edit", config_id=browser)
    page = client.post(edit_url, data={'label': 'renamed', 'connection_url': PRIVATE_BROWSER}, follow_redirects=True).data.decode()
    assert 'Browser config updated' in page and _saved_browser(datastore, 'renamed')
    page = client.post(edit_url, data={'label': 'renamed', 'connection_url': 'ws://10.0.0.1:3000'}, follow_redirects=True).data.decode()
    assert 'This browser is at a private or reserved address' in page
    assert datastore.browser_config_store.get(browser)['browser_config']['connection_url'] == PRIVATE_BROWSER

    # The browsers page says so, by its name and without its address
    shown = _browser_warnings_shown(client)
    assert 'The browser "renamed" (added in Settings) is at a private or reserved address' in shown
    assert 's3cr3t-token' not in shown and '127.0.0.1' not in shown

    # A check that uses it is refused, and so is the live preview
    async def url_is_fine(self):
        return None
    monkeypatch.setattr(difference_detection_processor, 'validate_url_is_fetchable', url_is_fine)
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'fetch_backend': browser})
    client.post(url_for("ui.form_watch_checknow", uuid=uuid), follow_redirects=True)
    wait_for_all_checks(client)
    watch = datastore.data['watching'][uuid]
    assert 'The browser "renamed" (added in Settings) is at a private or reserved address' in (watch.get('last_error') or '')
    assert watch.history_n == 0
    res = client.post(url_for('add_watch_ui.add_watch_ui_snapshot'),
                      data={'url': 'http://93.184.216.34/', 'fetch_backend': browser})
    assert res.status_code == 400 and b'is at a private or reserved address' in res.data
    res = client.post(url_for("browser_steps.browsersteps_start_session", uuid=uuid))
    assert res.status_code == 401 and b'is at a private or reserved address' in res.data
    delete_all_watches(client)
    datastore.browser_config_store.delete(browser)

    # A public address is fine, without anything being allowed
    assert 'is at a private or reserved address' not in _add_browser(client, 'ws://93.184.216.34:3000')
    datastore.browser_config_store.delete(_saved_browser(datastore))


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
    # By the name it has in Settings, so it is clear which one
    assert 'The proxy "mine" (added in Settings) is at a private or reserved address' in reason and 'ALLOW_PROXIES_IANA_PRIVATE=true' in reason
    assert '127.0.0.1' not in reason and 's3cr3t' not in reason, "A proxy URL has its password in it"
    reason = refusal(datastore, None, PRIVATE_BROWSER)
    assert 'This browser is at a private or reserved address' in reason and 'ALLOW_BROWSERS_IANA_PRIVATE=true' in reason
    assert '127.0.0.1' not in reason and 's3cr3t' not in reason
    stealthy = datastore.browser_config_store.add('stealthy', 'html_external_cdp', {'connection_url': PRIVATE_BROWSER})
    reason = refusal(datastore, None, PRIVATE_BROWSER)
    assert 'The browser "stealthy" (added in Settings) is at a private or reserved address' in reason
    assert '127.0.0.1' not in reason and 's3cr3t' not in reason
    datastore.browser_config_store.delete(stealthy)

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
    assert 'The proxy "mine" (added in Settings) is at a private or reserved address' in (watch.get('last_error') or '')
    assert watch.history_n == 0

    os.unlink(os.path.join(datastore_path, 'proxies.json'))
    datastore.data['settings']['requests']['extra_proxies'] = []
    delete_all_watches(client)


def _warnings_shown(page):
    """(what was flashed, what is next to the Extra Proxies list) of a settings page."""
    import html
    import re
    flashed = ' '.join(re.findall(r'<li class="warning">(.*?)</li>', page, re.S))
    by_the_list = re.search(r'id="private-endpoint-warnings">(.*?)<div class="pure-control-group" id="extra-proxies-setting"', page, re.S)
    return html.unescape(flashed), html.unescape(by_the_list.group(1) if by_the_list else '')


def _browser_warnings_shown(client):
    import html
    import re
    page = client.get(url_for("ui.browser_config.browsers_overview")).data.decode()
    found = re.search(r'id="private-endpoint-warnings">(.*?)</div>\s*</div>', page, re.S)
    return html.unescape(found.group(1) if found else '')


def test_proxies_page_warns_about_saved_private_proxy(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    """One that was saved before the limit stays saved and is refused when a check uses it: the settings page
    says so, by its name."""
    datastore = client.application.config.get('DATASTORE')
    requests_settings = datastore.data['settings']['requests']
    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')
    # The operator's own is never warned about
    with open(os.path.join(datastore_path, 'proxies.json'), 'w') as f:
        json.dump({'operators-own': {'label': 'Operators own', 'url': PRIVATE_PROXY}}, f)
    requests_settings['extra_proxies'] = [{'proxy_name': 'old-internal', 'proxy_url': PRIVATE_PROXY},
                                          {'proxy_name': 'public-one', 'proxy_url': 'http://93.184.216.34:3128'}]
    fields = {"requests-extra_proxies-0-proxy_name": "old-internal", "requests-extra_proxies-0-proxy_url": PRIVATE_PROXY,
              "requests-extra_proxies-1-proxy_name": "public-one", "requests-extra_proxies-1-proxy_url": "http://93.184.216.34:3128"}

    proxy_warning = ('The proxy "old-internal" (added in Settings) is at a private or reserved address, which is not allowed. '
                     'Set ALLOW_PROXIES_IANA_PRIVATE=true to allow it (or ALLOW_IANA_RESTRICTED_ADDRESSES=true, which '
                     'allows it for everything), or add its hostname or address to ALLOW_IANA_PRIVATE_HOSTS, and restart. Until then, checks that use it are refused.')

    def assert_no_secrets(text):
        for secret in ('s3cr3t-pw', 's3cr3t-token', 'someuser', '127.0.0.1'):
            assert secret not in text, "Only the name, an address has its password in it"

    # Opening the page: next to the lists, nothing flashed
    flashed, by_the_list = _warnings_shown(client.get(url_for("settings.proxies_page")).data.decode())
    assert not flashed
    assert proxy_warning in by_the_list
    assert 'public-one' not in by_the_list and 'Operators own' not in by_the_list
    assert_no_secrets(by_the_list)

    # Saving: it is saved, and flashed too
    page = _save_proxies(client, **fields)
    assert 'Settings updated' in page
    flashed, by_the_list = _warnings_shown(page)
    for shown in (flashed, by_the_list):
        assert proxy_warning in shown
        assert 'public-one' not in shown and 'Operators own' not in shown
        assert_no_secrets(shown)
    assert [e for e in requests_settings['extra_proxies'] if e.get('proxy_url') == PRIVATE_PROXY], "Still saved"

    # A save that is refused (a new private one) flashes its error only
    page = _save_proxies(client, **{**fields, "requests-extra_proxies-2-proxy_name": "new-internal",
                                     "requests-extra_proxies-2-proxy_url": "http://10.0.0.1:3128"})
    assert 'Settings updated' not in page and 'This proxy is at a private or reserved address' in page
    assert not _warnings_shown(page)[0]

    # Allowed: nothing to warn about
    monkeypatch.setenv('ALLOW_PROXIES_IANA_PRIVATE', 'true')
    assert _warnings_shown(_save_proxies(client, **fields)) == ('', '')
    assert _warnings_shown(client.get(url_for("settings.proxies_page")).data.decode()) == ('', '')

    os.unlink(os.path.join(datastore_path, 'proxies.json'))
    requests_settings['extra_proxies'] = []


def test_private_proxy_from_group_or_system_default_is_refused(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    """The refusal is on the proxy the check ends up with, so it is the same when a group or the system default
    chose it, and the watch list says which proxy it was."""
    import html
    import socket
    import threading

    # Stands in for the proxy, to see that nothing connects to it
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(5)
    connections = []

    def accept():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            connections.append(1)
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            conn.close()
    threading.Thread(target=accept, daemon=True).start()

    datastore = client.application.config.get('DATASTORE')
    requests_settings = datastore.data['settings']['requests']
    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')
    datastore.data['settings']['application']['fetch_backend'] = 'html_requests'
    requests_settings['extra_proxies'] = [
        {'proxy_name': 'old-internal', 'proxy_url': f'http://someuser:s3cr3t-pw@127.0.0.1:{listener.getsockname()[1]}'}]
    private_proxy = next(k for k, p in datastore.proxy_list.items() if p.get('from_settings'))

    async def url_is_fine(self):
        return None
    monkeypatch.setattr(difference_detection_processor, 'validate_url_is_fetchable', url_is_fine)

    def group(title, mode):
        uuid = datastore.add_tag(title=title)
        datastore.data['settings']['application']['tags'][uuid].update({'proxy': private_proxy, 'proxy_group_mode': mode})
        return uuid

    def check_is_refused(uuid, why):
        assert datastore.get_preferred_proxy_for_watch(uuid=uuid) == private_proxy, why
        client.get(url_for("ui.form_watch_checknow", uuid=uuid), follow_redirects=True)
        wait_for_all_checks(client)
        watch = datastore.data['watching'][uuid]
        assert 'The proxy "old-internal" (added in Settings) is at a private or reserved address' in (watch.get('last_error') or ''), why
        assert watch.history_n == 0, why
        assert not connections, f"Nothing went to the proxy - {why}"
        page = html.unescape(client.get(url_for("watchlist.index")).data.decode())
        assert 'The proxy "old-internal" (added in Settings) is at a private or reserved address' in page, why
        assert 'ALLOW_PROXIES_IANA_PRIVATE=true' in page
        assert 's3cr3t-pw' not in page and 'someuser' not in page
        delete_all_watches(client)

    try:
        # System default (Settings), nothing on the watch
        requests_settings['proxy'] = private_proxy
        uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))
        check_is_refused(uuid, "system default")

        # A group that is switched off changes nothing
        requests_settings['proxy'] = 'no-proxy'
        uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'tags': [group('Off', 'off')]})
        assert datastore.get_preferred_proxy_for_watch(uuid=uuid) == 'no-proxy'
        delete_all_watches(client)

        # A group, for a watch with none of its own
        uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'tags': [group('Fallback', 'fallback')]})
        check_is_refused(uuid, "group as fallback")

        # A group, instead of the watch's own
        datastore.data['settings']['application']['tags'].clear()
        uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True),
                                   extras={'proxy': 'no-proxy', 'tags': [group('Replace', 'replace')]})
        check_is_refused(uuid, "group that replaces the watch's own")

        # For one check only (the recheck was queued with it)
        from changedetectionio import queuedWatchMetaData, worker_pool
        from changedetectionio.flask_app import update_q
        datastore.data['settings']['application']['tags'].clear()
        uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'proxy': 'no-proxy'})
        worker_pool.queue_item_async_safe(update_q, queuedWatchMetaData.PrioritizedItem(
            priority=1, item={'uuid': uuid, 'proxy': private_proxy}))
        wait_for_all_checks(client)
        watch = datastore.data['watching'][uuid]
        assert 'The proxy "old-internal" (added in Settings) is at a private or reserved address' in (watch.get('last_error') or '')
        assert watch.history_n == 0 and not connections

        # The scan of a watch through every proxy ("Check/Scan all")
        import time
        uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'proxy': 'no-proxy', 'paused': True})
        client.post(url_for("check_proxies.start_check", uuid=uuid))
        for _ in range(100):
            scan = client.get(url_for("check_proxies.get_recheck_status", uuid=uuid)).json
            if scan[private_proxy]['status'] != 'RUNNING':
                break
            time.sleep(0.1)
        assert 'The proxy "old-internal" (added in Settings) is at a private or reserved address' in html.unescape(scan[private_proxy]['text'])
        assert not connections

        # The live Browser Steps page: refused before a browser is asked for
        datastore.data['watching'][uuid]['proxy'] = private_proxy
        res = client.post(url_for("browser_steps.browsersteps_start_session", uuid=uuid))
        assert res.status_code == 401
        assert 'The proxy "old-internal" (added in Settings) is at a private or reserved address' in res.data.decode()
        assert 's3cr3t-pw' not in res.data.decode() and not connections
        delete_all_watches(client)

        # The stand-in does see a check that is let through to it (allowed for everything: the watch URL of a
        # test is a local one too)
        monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'true')
        requests_settings['proxy'] = private_proxy
        uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True))
        client.get(url_for("ui.form_watch_checknow", uuid=uuid), follow_redirects=True)
        wait_for_all_checks(client)
        assert connections, "Allowed, so the proxy is connected to"
    finally:
        listener.close()
        requests_settings['proxy'] = None
        requests_settings['extra_proxies'] = []
        datastore.data['settings']['application']['tags'].clear()
        delete_all_watches(client)

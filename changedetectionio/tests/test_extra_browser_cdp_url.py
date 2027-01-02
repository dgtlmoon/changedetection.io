#!/usr/bin/env python3
"""An external browser at a ws:// or wss:// address is a Chrome DevTools (CDP) endpoint, Selenium can't connect to it,
so it is fetched with Playwright even when the system browser is Selenium.
https://github.com/dgtlmoon/changedetection.io/issues/2538"""

import sys

import pytest
from flask import url_for

from changedetectionio import content_fetchers
from changedetectionio.content_fetchers import resolve_content_fetcher
from changedetectionio.content_fetchers.playwright import fetcher as playwright_fetcher
from changedetectionio.content_fetchers.webdriver_selenium import fetcher as selenium_fetcher

from .util import delete_all_watches, wait_for_all_checks


@pytest.fixture
def external_browser(client, live_server, datastore_path, monkeypatch):
    """(datastore, id of a saved external browser), with Selenium as the system browser"""
    monkeypatch.setattr(content_fetchers, 'html_webdriver', selenium_fetcher)
    datastore = client.application.config.get('DATASTORE')
    browser = datastore.browser_config_store.add('self hosted', 'html_external_cdp',
                                                 {'connection_url': 'WS://sockpuppetbrowser:3000?stealth=1'})
    yield datastore, browser
    datastore.browser_config_store.delete(browser)
    delete_all_watches(client)


def test_external_browser_uses_playwright_when_system_browser_is_selenium(client, live_server, measure_memory_usage,
                                                                          datastore_path, external_browser):
    datastore, browser = external_browser
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True, 'fetch_backend': browser})
    fetcher, backend_name, _, config = resolve_content_fetcher(datastore.data['watching'][uuid], datastore)
    assert issubclass(fetcher, playwright_fetcher)
    assert backend_name == 'html_external_cdp'
    assert config.connection_url == 'WS://sockpuppetbrowser:3000?stealth=1'


def test_external_browser_says_when_playwright_is_not_installed(client, live_server, measure_memory_usage,
                                                                datastore_path, external_browser, monkeypatch):
    """Playwright is not available on all platforms, the watch's error says that it is missing"""
    datastore, browser = external_browser
    # None here is how Python says "can't be imported"
    monkeypatch.setitem(sys.modules, 'playwright', None)
    monkeypatch.setitem(sys.modules, 'playwright.async_api', None)

    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'fetch_backend': browser})
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    watch = datastore.data['watching'][uuid]
    assert 'needs the Playwright library, which is not installed' in str(watch.get('last_error'))
    assert watch.history_n == 0

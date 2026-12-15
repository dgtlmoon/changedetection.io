#!/usr/bin/env python3
"""An extra browser at a ws:// or wss:// address is a Chrome DevTools (CDP) endpoint, Selenium can't connect to it,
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
def extra_browsers(client, live_server, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    datastore.data['settings']['requests']['extra_browsers'] = [
        {'browser_name': 'scraping browser', 'browser_connection_url': 'wss://user:pass@brd.example.com:9222'},
        {'browser_name': 'self hosted', 'browser_connection_url': 'WS://sockpuppetbrowser:3000?stealth=1'},
        {'browser_name': 'selenium grid', 'browser_connection_url': 'http://selenium-grid:4444/wd/hub'},
    ]
    yield datastore
    datastore.data['settings']['requests']['extra_browsers'] = []
    delete_all_watches(client)


def _resolve(datastore, browser_name):
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True),
                               extras={'paused': True, 'fetch_backend': f"extra_browser_{browser_name}"})
    return resolve_content_fetcher(datastore.data['watching'][uuid], datastore)


def test_cdp_extra_browser_uses_playwright_when_system_browser_is_selenium(client, live_server, measure_memory_usage,
                                                                           datastore_path, extra_browsers, monkeypatch):
    monkeypatch.setattr(content_fetchers, 'html_webdriver', selenium_fetcher)

    fetcher, backend_name, connection_url = _resolve(extra_browsers, 'scraping browser')
    assert fetcher is playwright_fetcher
    assert backend_name == 'html_webdriver'
    assert connection_url == 'wss://user:pass@brd.example.com:9222'

    fetcher, _, connection_url = _resolve(extra_browsers, 'self hosted')
    assert fetcher is playwright_fetcher, "The scheme is case insensitive"
    assert connection_url == 'WS://sockpuppetbrowser:3000?stealth=1'

    fetcher, _, connection_url = _resolve(extra_browsers, 'selenium grid')
    assert fetcher is selenium_fetcher, "An http(s) extra browser is a WebDriver address, Selenium keeps it"
    assert connection_url == 'http://selenium-grid:4444/wd/hub'


def test_cdp_extra_browser_says_when_playwright_is_not_installed(client, live_server, measure_memory_usage,
                                                                 datastore_path, extra_browsers, monkeypatch):
    """Playwright is not available on all platforms, the watch's error says that it is missing"""
    monkeypatch.setattr(content_fetchers, 'html_webdriver', selenium_fetcher)
    # None here is how Python says "can't be imported"
    monkeypatch.setitem(sys.modules, 'playwright', None)
    monkeypatch.setitem(sys.modules, 'playwright.async_api', None)

    uuid = extra_browsers.add_watch(url=url_for('test_endpoint', _external=True),
                                    extras={'fetch_backend': 'extra_browser_self hosted'})
    client.get(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    watch = extra_browsers.data['watching'][uuid]
    assert 'needs the Playwright library, which is not installed' in str(watch.get('last_error'))
    assert watch.history_n == 0


def test_cdp_extra_browser_keeps_a_cdp_system_browser(client, live_server, measure_memory_usage, datastore_path,
                                                      extra_browsers, monkeypatch):
    class OtherCdpBrowser(playwright_fetcher):
        """Stands in for the Puppeteer fetcher (FAST_PUPPETEER_CHROME_FETCHER), which speaks CDP itself"""

    monkeypatch.setattr(content_fetchers, 'html_webdriver', OtherCdpBrowser)
    fetcher, _, connection_url = _resolve(extra_browsers, 'scraping browser')
    assert fetcher is OtherCdpBrowser
    assert connection_url == 'wss://user:pass@brd.example.com:9222'

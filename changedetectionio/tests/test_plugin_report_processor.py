#!/usr/bin/env python3
"""What a processor plugin with its own report needs from the plugin API: fetch other URLs than the watch's during a
check, and keep the "what changed" part of the last report out of the next comparison."""
import asyncio
import json
import time

import pytest
from flask import url_for

from changedetectionio.plugin_api import UrlFetchFailed, Watch, difference_detection_processor, hookimpl
from changedetectionio.pluggy_interface import plugin_manager
from changedetectionio.tests.util import delete_all_watches, new_mcp_token

REPORT = "URLs: {count}\n\nCHANGES\nnew  /{page}\n"


@pytest.fixture
def report_watch(client, live_server, monkeypatch):
    """A watch with two reports, and the Watch class of a processor that takes CHANGES out of the older one"""
    monkeypatch.setattr(Watch, 'snapshot_to_diff_from', lambda self, contents: contents.split('\nCHANGES\n')[0])
    datastore = client.application.config['DATASTORE']
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True, 'title': 'report'})
    watch = datastore.data['watching'][uuid]
    now = int(time.time())
    watch.save_history_blob(REPORT.format(count=10, page='from-last-time'), str(now - 200), 'a')
    watch.save_history_blob(REPORT.format(count=11, page='from-this-time'), str(now - 100), 'b')
    yield watch
    delete_all_watches(client)


def _only_this_time(text):
    assert 'from-this-time' in text
    assert 'from-last-time' not in text


def test_default_compares_the_whole_snapshot(client, live_server):
    datastore = client.application.config['DATASTORE']
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True})
    for contents in ('text\nCHANGES\nx', '', b'\x89PNG'):
        assert datastore.data['watching'][uuid].snapshot_to_diff_from(contents) is contents
    delete_all_watches(client)


def test_last_changes_are_not_in_a_notification(client, report_watch):
    from changedetectionio.notification_service import NotificationContextData, NotificationService
    service = NotificationService(datastore=client.application.config['DATASTORE'], notification_q=None)
    n_object = service.queue_notification_for_watch(NotificationContextData(), report_watch)
    _only_this_time(str(n_object['current_snapshot']))
    assert 'from-last-time' not in n_object['prev_snapshot']
    # The report itself is as it was saved
    assert 'from-last-time' in report_watch.get_history_snapshot(timestamp=list(report_watch.history)[0])


def test_last_changes_are_not_in_the_difference(client, live_server, report_watch):
    uuid = report_watch['uuid']
    _only_this_time(client.get(url_for('ui.ui_diff.diff_history_page', uuid=uuid)).data.decode())
    _only_this_time(client.get(url_for('ui.ui_diff.download_patch', uuid=uuid)).data.decode())

    api_key = client.application.config['DATASTORE'].data['settings']['application'].get('api_access_token')
    res = client.get(url_for('watchhistorydiff', uuid=uuid, from_timestamp='previous', to_timestamp='latest'),
                     headers={'x-api-key': api_key})
    assert res.status_code == 200
    _only_this_time(res.data.decode())


def test_last_changes_are_not_in_a_changes_report(client, report_watch):
    from changedetectionio.changes_report import watch_changes
    now = int(time.time())
    for mode in ('net_change', 'each'):
        _only_this_time(json.dumps(watch_changes(report_watch, now - 150, now, mode=mode)))


def test_last_changes_are_not_in_mcp_answers(client, report_watch):
    client.application.config['DATASTORE'].data['settings']['application']['mcp_enabled'] = True
    token = new_mcp_token(client)
    for tool in ('get_diff', 'get_watch'):
        res = client.post('/mcp/v1', headers={'x-api-key': token}, json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': tool, 'arguments': {'watch': report_watch['uuid']}}})
        assert not res.json['result'].get('isError'), res.json
        _only_this_time(json.dumps(res.json))


@pytest.fixture
def processor(client, live_server):
    datastore = client.application.config['DATASTORE']

    def make(**extras):
        uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True, **extras})
        return difference_detection_processor(datastore=datastore, watch_uuid=uuid)

    yield make
    delete_all_watches(client)


def test_fetch_url_sends_what_the_watch_sends(processor, live_server):
    class Plugin:
        @hookimpl
        def fetch_request_alter(self, watch, datastore, request):
            asked.append(request['url'])
            request['headers']['X-From-A-Plugin'] = 'yes'

    asked = []
    here = url_for('test_headers', _external=True)
    handler = processor(headers={'X-Mine': '{{ 40 + 2 }}'})
    plugin_manager.register(Plugin(), name='fetch-url-test')
    try:
        answer = asyncio.run(handler.fetch_url(here))
        assert answer.status_code == 200
        assert b'X-Mine:42' in answer.content.replace(b' ', b'')
        assert b'X-From-A-Plugin:yes' in answer.content.replace(b' ', b'')
        assert asked == [here]

        # Another site: no plugin is asked to add its login (nobody listens at port 1)
        with pytest.raises(UrlFetchFailed):
            asyncio.run(handler.fetch_url('http://127.0.0.1:1/'))
        assert asked == [here]
    finally:
        plugin_manager.unregister(name='fetch-url-test')


def test_fetch_url_that_is_no_url(processor):
    handler = processor()
    for url in ('http://[oops', 'file:///etc/passwd', ''):
        with pytest.raises(UrlFetchFailed):
            asyncio.run(handler.fetch_url(url))


def test_fetch_url_goes_through_the_watchs_proxy(processor, monkeypatch):
    handler = processor()
    monkeypatch.setattr(type(handler.datastore), 'proxy_list', {'p1': {'label': 'p1', 'url': 'http://127.0.0.1:1'}})
    handler.queued_metadata = {'proxy': 'p1'}
    # Nobody listens there, so it can only fail when the proxy is used
    with pytest.raises(UrlFetchFailed, match='(?i)proxy'):
        asyncio.run(handler.fetch_url(url_for('test_endpoint', _external=True)))


@pytest.fixture
def browser(monkeypatch):
    from changedetectionio.content_fetchers.base import Fetcher
    asked = []

    class Browser(Fetcher):
        does = None

        def __init__(self, proxy_override=None, custom_browser_connection_url=None, **kwargs):
            super().__init__(**kwargs)
            self.proxy = proxy_override

        async def run(self, **kwargs):
            asked.append({**kwargs, 'proxy': self.proxy, 'steps': self.browser_steps, 'js': self.webdriver_js_execute_code})
            self.status_code, self.headers, self.content = 404, {'CF-Mitigated': 'challenge'}, '<html>nothing'
            if Browser.does:
                await Browser.does(self)

        async def quit(self, watch=None):
            asked[-1]['closed'] = True

        def get_error(self): return None
        def get_last_status_code(self): return self.status_code
        def is_ready(self): return True

    from changedetectionio import content_fetchers
    monkeypatch.setattr(content_fetchers, 'html_stand_in_browser', Browser, raising=False)
    Browser.asked = asked
    return Browser


def test_fetch_url_with_the_watchs_browser_and_proxy(processor, browser, monkeypatch):
    here = url_for('test_endpoint', _external=True)
    handler = processor(fetch_backend='html_stand_in_browser', headers={'Authorization': 'secret', 'User-Agent': 'the-agent'},
                        webdriver_js_execute_code='buy()', browser_steps=[{'operation': 'Click element', 'selector': '#buy', 'optional_value': ''}])
    monkeypatch.setattr(type(handler.datastore), 'proxy_list', {'p1': {'label': 'p1', 'url': 'http://127.0.0.1:1'}})
    handler.queued_metadata = {'proxy': 'p1'}

    async def lands_elsewhere(fetcher):
        fetcher.final_url, fetcher.response_time = here + '/to', 42
    browser.does = lands_elsewhere
    answer = asyncio.run(handler.fetch_url(here + '#part', with_watch_fetcher=True))
    # An error status is an answer
    assert (answer.status_code, answer.url, answer.content, answer.response_time) == (404, here + '/to', b'<html>nothing', 42)
    assert answer.headers.get('cf-mitigated') == 'challenge', "any upper/lower case"
    asked = browser.asked[-1]
    assert asked['proxy'] == 'http://127.0.0.1:1' and asked['ignore_status_codes'] and asked['closed']
    assert asked['request_headers']['Authorization'] == 'secret'
    assert not asked['steps'] and not asked['js'], "those are for the page of the watch"

    # The browser leaves the #part out, that is no redirect
    async def stays(fetcher):
        fetcher.final_url = here
    browser.does = stays
    answer = asyncio.run(handler.fetch_url(here + '#part', with_watch_fetcher=True, read_body=False))
    assert answer.url == here + '#part' and answer.content == b''

    # Another site gets no secrets
    asyncio.run(handler.fetch_url('http://127.0.0.1:1/', with_watch_fetcher=True))
    assert dict(browser.asked[-1]['request_headers']) == {'User-Agent': 'the-agent'}


def test_fetch_url_is_plain_unless_asked(processor, browser):
    handler = processor(fetch_backend='html_stand_in_browser')
    assert asyncio.run(handler.fetch_url(url_for('test_endpoint', _external=True))).status_code == 200
    # And a browser that doesn't know the status code is no use for this
    browser.supports_status_code = False
    assert asyncio.run(handler.fetch_url(url_for('test_endpoint', _external=True), with_watch_fetcher=True)).status_code == 200
    assert browser.asked == []


def test_fetch_url_with_a_browser_that_fails(processor, browser, monkeypatch):
    from changedetectionio.content_fetchers.exceptions import BrowserConnectError, PageUnloadable
    here = url_for('test_endpoint', _external=True)
    handler = processor(fetch_backend='html_stand_in_browser')

    async def does(fetcher):
        fetcher.status_code = None
        raise PageUnloadable(url=here, message='net::ERR_CONNECTION_REFUSED')
    browser.does = does
    with pytest.raises(UrlFetchFailed, match='ERR_CONNECTION_REFUSED'):
        asyncio.run(handler.fetch_url(here, with_watch_fetcher=True))
    assert browser.asked[-1]['closed']

    async def hangs(fetcher):
        fetcher.status_code = None
        await asyncio.sleep(30)
    browser.does = hangs
    with pytest.raises(UrlFetchFailed, match='too long'):
        asyncio.run(handler.fetch_url(here, with_watch_fetcher=True, timeout=0.1))
    assert browser.asked[-1]['closed']

    # It had its answer, only the rest went wrong
    async def no_screenshot(fetcher):
        raise RuntimeError("no screenshot")
    browser.does = no_screenshot
    assert asyncio.run(handler.fetch_url(here, with_watch_fetcher=True)).status_code == 404

    # Says nothing about the URL
    async def not_there(fetcher):
        raise BrowserConnectError(msg="no browser")
    browser.does = not_there
    with pytest.raises(BrowserConnectError):
        asyncio.run(handler.fetch_url(here, with_watch_fetcher=True))

    asked = len(browser.asked)
    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')
    for url in (here, 'file:///etc/passwd', 'http://[oops', ''):
        with pytest.raises(UrlFetchFailed):
            asyncio.run(handler.fetch_url(url, with_watch_fetcher=True))
    assert len(browser.asked) == asked

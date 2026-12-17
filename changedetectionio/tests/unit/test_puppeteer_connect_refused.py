#!/usr/bin/env python3

"""A browser endpoint that refuses the connection (wrong token, IP not allowed) says so with an HTTP status.

That status has to reach the user as "check your access", whichever way the websocket client reports it.
"""

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest


@pytest.fixture
def refusing_endpoint(request):
    status = request.param

    class Refuse(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def do_GET(self):
            self.send_response(status)
            self.send_header('Content-Length', '0')
            self.send_header('Connection', 'close')
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Refuse)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f'ws://127.0.0.1:{server.server_port}', status
    server.shutdown()
    server.server_close()


def _connect(browser_url):
    from changedetectionio.content_fetchers.puppeteer import fetcher

    browser = fetcher(custom_browser_connection_url=browser_url)
    asyncio.run(browser.run(url='http://127.0.0.1:1/', watch_uuid='refused-test', fetch_favicon=False,
                            current_include_filters=None, request_headers={}, request_method='GET', timeout=5))


@pytest.mark.parametrize('refusing_endpoint', [401, 403, 429], indirect=True)
def test_a_refused_browser_connection_reports_its_status_code(refusing_endpoint):
    from changedetectionio.content_fetchers.exceptions import BrowserConnectError

    browser_url, status = refusing_endpoint
    with pytest.raises(BrowserConnectError) as error:
        _connect(f'{browser_url}/?token=wrong')

    assert f'Code {status}' in error.value.msg
    assert 'check your access' in error.value.msg


def test_a_browser_address_that_is_not_a_websocket_url_says_so():
    from changedetectionio.content_fetchers.exceptions import BrowserConnectError

    with pytest.raises(BrowserConnectError) as error:
        _connect('not-a-websocket-address')

    assert 'check your browser connection address' in error.value.msg


def test_a_browser_that_is_not_there_is_not_reported_as_refused_access():
    from changedetectionio.content_fetchers.exceptions import BrowserConnectError

    with pytest.raises(BrowserConnectError) as error:
        _connect('ws://127.0.0.1:1')

    assert 'check your access' not in error.value.msg
    assert 'Error connecting to the browser' in error.value.msg

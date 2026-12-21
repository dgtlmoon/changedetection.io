"""Exercise a remote HTML fetcher without giving CI an API key or a public network dependency."""

import asyncio
import json
import time
from unittest.mock import AsyncMock

import httpx
import pytest
from flask import url_for

from .util import (
    clear_plugin_discovery_caches,
    delete_all_watches,
    import_example_plugin,
    wait_for_all_checks,
)

URL = 'https://shop.example.org/item'
KEY = 'test-context-key'
HTML = '<html><body><h1>Café £12</h1><h1>Tea £6</h1><p>Ignore me</p></body></html>'


@pytest.fixture
def plugin(monkeypatch):
    module = import_example_plugin('fetcher/contextdev', 'cdio_example_contextdev')
    module.register_content_fetcher()
    monkeypatch.setenv('CDIO_CONTEXTDEV_API_KEY', KEY)
    monkeypatch.setenv('CDIO_CONTEXTDEV_URLS', URL)
    # Keep DNS and the HTTP transport local, including in a worker thread.
    monkeypatch.setattr(
        asyncio.BaseEventLoop,
        'getaddrinfo',
        AsyncMock(return_value=[(2, 1, 6, '', ('93.184.216.34', 443))]),
    )
    return module


@pytest.fixture
def transport(monkeypatch):
    calls = []
    client = httpx.AsyncClient

    def install(reply):
        def send(request):
            calls.append(request)
            return reply(request)

        def create(**kwargs):
            assert kwargs['trust_env'] is False and kwargs['follow_redirects'] is False
            return client(transport=httpx.MockTransport(send), **kwargs)

        monkeypatch.setattr(httpx, 'AsyncClient', create)
        return calls

    return install


@pytest.fixture
def registered(live_server, plugin):
    from changedetectionio import content_fetchers
    from changedetectionio.pluggy_interface import plugin_manager

    if plugin_manager.is_registered(plugin):
        yield plugin
        return
    plugin_manager.register(plugin, plugin.__name__)
    content_fetchers._plugin_fetchers.update(content_fetchers.get_plugin_fetchers())
    clear_plugin_discovery_caches()
    try:
        yield plugin
    finally:
        content_fetchers._plugin_fetchers.pop(plugin.FETCHER_NAME, None)
        delattr(content_fetchers, plugin.FETCHER_NAME)
        plugin_manager.unregister(plugin)
        clear_plugin_discovery_caches()


def test_contextdev_monitor(client, live_server, registered, transport):
    replies = iter(
        [
            httpx.Response(200, json={'html': {'success': True, 'data': HTML}}),
            httpx.Response(
                200, json={'html': {'success': True, 'data': HTML.replace('£12', '£13')}}
            ),
            httpx.Response(429, text=KEY),
        ]
    )
    calls = transport(lambda _: next(replies))
    settings = live_server.app.config['DATASTORE'].data['settings']['application']
    headers = {'x-api-key': settings['api_access_token']}
    default_fetcher = settings['fetch_backend']
    try:
        result = client.post(
            url_for('createwatch'),
            headers=headers,
            json={
                'url': URL,
                'fetch_backend': 'html_contextdev',
                'include_filters': ['h1'],
                'headers': {'Cookie': 'private', 'Authorization': 'private'},
            },
        )
        assert result.status_code == 201, result.data
        wait_for_all_checks(client)
        history = client.get(
            url_for('watchsinglehistory', uuid=result.json['uuid'], timestamp='latest'),
            headers=headers,
        )
        assert history.status_code == 200
        assert 'Café £12' in history.get_data(as_text=True)
        assert settings['fetch_backend'] == default_fetcher
        (request,) = calls
        assert (
            request.method == 'POST' and str(request.url) == 'https://api.context.dev/v1/web/scrape'
        )
        assert json.loads(request.content) == {'url': URL, 'formats': {'html': True}, 'maxAgeMs': 0}
        assert request.headers['authorization'] == f'Bearer {KEY}'
        assert 'cookie' not in request.headers
        assert KEY.encode() not in history.data
        assert b'Ignore me' not in history.data
        uuid = result.json['uuid']
        history_url = url_for('watchhistory', uuid=uuid)
        recheck = url_for('watch', uuid=uuid, recheck=1)
        # History timestamps have one-second resolution.
        time.sleep(1)
        client.get(recheck, headers=headers)
        wait_for_all_checks(client)
        versions = client.get(history_url, headers=headers).json
        assert len(versions) == 2
        diff = client.get(
            url_for(
                'watchhistorydiff',
                uuid=uuid,
                from_timestamp='previous',
                to_timestamp='latest',
                changesOnly='true',
            ),
            headers=headers,
        )
        assert diff.status_code == 200
        assert 'Café £13' in diff.get_data(as_text=True)
        assert b'Tea' not in diff.data

        client.get(recheck, headers=headers)
        wait_for_all_checks(client)
        error = client.get(url_for('watch', uuid=uuid), headers=headers).json['last_error']
        assert '429' in error and KEY not in error
        assert client.get(history_url, headers=headers).json == versions
        assert len(calls) == 3
    finally:
        delete_all_watches(client)


@pytest.mark.parametrize(
    'target',
    [
        'http://example.org/',
        'https://127.1/',
        'https://10.1/',
        'https://0x7f000001/',
        'https://[::1]/',
        'https://user:pw@example.org/',
        'https://example.org:444/',
        'https://example.org/?signature=secret',
        'https://example.org/#secret',
        'https://host.local/',
        'https://example.org\\@other.example.org',
    ],
)
def test_unsafe_even_if_listed(plugin, monkeypatch, target):
    monkeypatch.setenv('CDIO_CONTEXTDEV_URLS', target)
    with pytest.raises(plugin.fetcher.ContextFetchError):
        asyncio.run(plugin.fetcher.ContextFetcher().run(url=target))
    asyncio.BaseEventLoop.getaddrinfo.assert_not_awaited()


def test_reject_before_request(plugin, monkeypatch, transport):
    calls = transport(lambda _: pytest.fail('Unexpected request'))
    fetcher = plugin.fetcher.ContextFetcher()
    for options in [{'request_method': 'POST'}, {'request_body': 'private'}, {'is_binary': True}]:
        with pytest.raises(plugin.fetcher.ContextFetchError):
            asyncio.run(fetcher.run(url=URL, **options))
    with pytest.raises(plugin.fetcher.ContextFetchError):
        asyncio.run(fetcher.run(url=URL + '/other'))
    for key in ['', 'bad\nkey']:
        monkeypatch.setenv('CDIO_CONTEXTDEV_API_KEY', key)
        with pytest.raises(plugin.fetcher.ContextFetchError):
            asyncio.run(fetcher.run(url=URL))
    monkeypatch.setenv('CDIO_CONTEXTDEV_API_KEY', KEY)
    fetcher.selected_proxy_url = 'http://proxy.example.org'
    with pytest.raises(plugin.fetcher.ContextFetchError, match='selected proxy'):
        asyncio.run(fetcher.run(url=URL))
    fetcher.selected_proxy_url = None
    asyncio.BaseEventLoop.getaddrinfo.assert_not_awaited()
    asyncio.BaseEventLoop.getaddrinfo.return_value.append((10, 1, 6, '', ('::1', 443)))
    with pytest.raises(plugin.fetcher.ContextFetchError):
        asyncio.run(fetcher.run(url=URL))
    assert not calls


@pytest.mark.parametrize('status', [301, 401, 402, 403, 429, 503])
def test_error_is_private_and_not_retried(plugin, transport, status):
    calls = transport(lambda _: httpx.Response(status, text=KEY, headers={'Location': URL}))
    with pytest.raises(plugin.fetcher.ContextFetchError, match=f'HTTP {status}') as exc:
        asyncio.run(plugin.fetcher.ContextFetcher().run(url=URL))
    assert len(calls) == 1 and KEY not in str(exc.value)


@pytest.mark.parametrize(
    'reply',
    [
        [],
        {},
        {'html': None},
        {'html': {'success': False, 'data': HTML}},
        {'html': {'success': True, 'data': ' '}},
        {'html': {'success': True, 'data': KEY}},
        {'partial': True, 'html': {'success': True, 'data': HTML}},
        {'html': {'truncated': True, 'success': True, 'data': HTML}},
        {'success': False, 'html': {'success': True, 'data': HTML}},
    ],
)
def test_invalid_html(plugin, transport, reply):
    transport(lambda _: httpx.Response(200, json=reply))
    with pytest.raises(plugin.fetcher.ContextFetchError):
        asyncio.run(plugin.fetcher.ContextFetcher().run(url=URL))


def test_limits_and_rotation(plugin, monkeypatch, transport):
    def rotated(_):
        monkeypatch.setenv('CDIO_CONTEXTDEV_API_KEY', 'replacement')
        return httpx.Response(200, json={'html': {'success': True, 'data': HTML}})

    transport(rotated)
    with pytest.raises(plugin.fetcher.ContextFetchError, match='settings changed'):
        asyncio.run(plugin.fetcher.ContextFetcher().run(url=URL))
    monkeypatch.setattr(plugin.fetcher, '_MAX_BYTES', 10)
    for body in [b'invalid', b'x' * 11]:
        transport(lambda _, data=body: httpx.Response(200, content=data))
        with pytest.raises(plugin.fetcher.ContextFetchError):
            asyncio.run(plugin.fetcher.ContextFetcher().run(url=URL))


@pytest.mark.parametrize(
    'error', [httpx.ConnectTimeout, httpx.ReadTimeout, httpx.ConnectError, asyncio.CancelledError]
)
def test_network_failure_and_cancellation(plugin, transport, error):
    def fail(_):
        raise error(KEY)

    transport(fail)
    if error is asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(plugin.fetcher.ContextFetcher().run(url=URL))
    else:
        with pytest.raises(plugin.fetcher.ContextFetchError) as exc:
            asyncio.run(plugin.fetcher.ContextFetcher().run(url=URL))
        assert KEY not in str(exc.value)
        assert ('timed out' in str(exc.value)) == issubclass(error, httpx.TimeoutException)


def test_revoked_during_dns_lookup(plugin, monkeypatch, transport):
    def revoke(*args, **kwargs):
        monkeypatch.delenv('CDIO_CONTEXTDEV_API_KEY')
        return [(2, 1, 6, '', ('93.184.216.34', 443))]

    asyncio.BaseEventLoop.getaddrinfo.side_effect = revoke
    calls = transport(lambda _: httpx.Response(200, json={'html': {'success': True, 'data': HTML}}))
    with pytest.raises(plugin.fetcher.ContextFetchError):
        asyncio.run(plugin.fetcher.ContextFetcher().run(url=URL))
    assert not calls

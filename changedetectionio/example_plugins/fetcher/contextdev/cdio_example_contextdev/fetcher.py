import asyncio
import ipaddress
import json
import os
import re
import socket

import httpx

from changedetectionio.plugin_api import Fetcher

_ENDPOINT = 'https://api.context.dev/v1/web/scrape'
_MAX_BYTES = 4 * 1024 * 1024


class ContextFetchError(Exception):
    """A message safe to show in the monitor's error field."""


def _allowed(url):
    return url in os.environ.get('CDIO_CONTEXTDEV_URLS', '').split()


async def _public_page(url):
    # Require explicit consent for the entire URL, not just its hostname. A path
    # can contain a private identifier even when the origin is public.
    if not _allowed(url):
        raise ContextFetchError('Add the exact public URL to CDIO_CONTEXTDEV_URLS first.')
    match = re.fullmatch(
        r'https://((?:[a-z0-9-]+\.)+[a-z]{2,63})(?:/[^\s?#\\]*)?', url, re.ASCII | re.I
    )
    if not match or not url.isprintable():
        raise ContextFetchError('Use a public HTTPS page without credentials, query or fragment.')
    host = match[1].lower()
    if host.endswith(('.localhost', '.internal', '.local', '.home.arpa', '.onion')):
        raise ContextFetchError('Only public pages can be sent to Context.dev.')
    answers = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    addresses = [ipaddress.ip_address(answer[4][0]) for answer in answers]
    if not addresses or any(not ip.is_global or ip.is_multicast for ip in addresses):
        raise ContextFetchError('Only public pages can be sent to Context.dev.')


async def _scrape(url, timeout):
    key = os.environ.get('CDIO_CONTEXTDEV_API_KEY', '')
    if not re.fullmatch(r'[A-Za-z0-9._~+/-]+=*', key):
        raise ContextFetchError('Set CDIO_CONTEXTDEV_API_KEY before using this fetcher.')
    await _public_page(url)
    if os.environ.get('CDIO_CONTEXTDEV_API_KEY') != key or not _allowed(url):
        raise ContextFetchError('Context.dev settings changed during the check.')
    # No monitor headers, proxy, cookies, redirects or environment credentials.
    headers = {'Authorization': f'Bearer {key}', 'Accept-Encoding': 'identity'}
    data = {'url': url, 'formats': {'html': True}, 'maxAgeMs': 0}
    async with httpx.AsyncClient(
        timeout=timeout, trust_env=False, follow_redirects=False
    ) as client:
        async with client.stream('POST', _ENDPOINT, headers=headers, json=data) as response:
            if response.status_code != 200:
                raise ContextFetchError(f'Context.dev returned HTTP {response.status_code}.')
            if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                raise ContextFetchError('Unexpected Context.dev response encoding.')
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > _MAX_BYTES:
                    raise ContextFetchError('Context.dev response exceeded the size limit.')
                body.extend(chunk)

    if os.environ.get('CDIO_CONTEXTDEV_API_KEY') != key or not _allowed(url):
        raise ContextFetchError('Context.dev settings changed during the check.')
    reply = json.loads(body)
    html = reply.get('html') if isinstance(reply, dict) else None
    if (
        not isinstance(html, dict)
        or html.get('success') is not True
        or reply.get('success', True) is not True
        or reply.get('partial')
        or html.get('truncated')
    ):
        raise ContextFetchError('Context.dev could not retrieve HTML.')
    content = html.get('data')
    if not isinstance(content, str) or not content.strip() or key in content:
        raise ContextFetchError('Context.dev returned unusable HTML.')
    return content


class ContextFetcher(Fetcher):
    fetcher_description = 'Context.dev (send public URL for each check)'
    # A successful scrape is not proof of the origin's HTTP status.
    supports_status_code = False

    async def run(
        self,
        url=None,
        timeout=None,
        request_method=None,
        request_body=None,
        is_binary=False,
        **kwargs,
    ):
        if request_method not in (None, 'GET') or request_body or is_binary:
            raise ContextFetchError('Context.dev only supports GET checks for public HTML pages.')
        if getattr(self, 'selected_proxy_url', None):
            raise ContextFetchError('Context.dev cannot use the selected proxy.')
        timeout = min(timeout or 30, 60)
        try:
            async with asyncio.timeout(timeout):
                content = await _scrape(url, timeout)
                raw = content.encode('utf-8')
        except ContextFetchError:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise ContextFetchError('Context.dev check timed out.') from None
        except (OSError, httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError):
            # Never include exception details, response data or credentials in watch errors.
            raise ContextFetchError(
                'Context.dev request failed or returned invalid JSON.'
            ) from None

        self.status_code = 200
        self.headers = {'content-type': 'text/html; charset=utf-8'}
        self.content = content
        self.raw_content = raw

    async def quit(self, watch=None):
        pass

    def get_error(self):
        return self.error

    def get_last_status_code(self):
        return self.status_code

    def screenshot_step(self, step_n):
        return None

    def is_ready(self):
        return bool(
            os.environ.get('CDIO_CONTEXTDEV_API_KEY') and os.environ.get('CDIO_CONTEXTDEV_URLS')
        )

from flask_babel import lazy_gettext as _l
from loguru import logger
from urllib.parse import urljoin, urlparse
import hashlib
import os
import re
import time
import asyncio
from dataclasses import dataclass, field

from changedetectionio import strtobool
from changedetectionio.content_fetchers.exceptions import BrowserStepsInUnsupportedFetcher, EmptyReply, Non200ErrorCodeReceived, UrlFetchFailed
from changedetectionio.content_fetchers.base import Fetcher
from changedetectionio.restricted_address_guard import refuse_restricted_addresses
from changedetectionio.validate_url import is_fetch_url_allowed, is_url_private_or_parser_confused


# The headers of a watch that go along when a redirect leaves the site of the watch's URL: how to answer, never who
# is asking. All others (Authorization, Cookie, an API key under any name) are that site's and stay with it.
HEADERS_KEPT_FOR_ANOTHER_SITE = frozenset((
    'accept', 'accept-charset', 'accept-encoding', 'accept-language', 'cache-control', 'dnt', 'pragma',
    'upgrade-insecure-requests', 'user-agent',
))


def headers_for_another_site(headers):
    return {k: v for k, v in (headers or {}).items()
            if k.lower() in HEADERS_KEPT_FOR_ANOTHER_SITE or k.lower().startswith('sec-')}


@dataclass
class UrlResponse:
    """What difference_detection_processor.fetch_url() gives back, whatever the status code."""
    url: str  # After redirects
    status_code: int
    headers: dict = field(repr=False)  # Any upper/lower case
    content: bytes = field(repr=False)
    response_time: int | None = None  # Milliseconds until the server began to answer, redirects included. None: not known


# "html_requests" is listed as the default fetcher in store.py!
class fetcher(Fetcher):
    fetcher_description = _l("Basic fast Plaintext/HTTP Client")
    fetcher_short_description = _l("Plain HTTP")
    supports_cookies = True
    # Only the plain client honours a per-profile request timeout (browsers use their own
    # navigation timeouts). The per-profile User-Agent is honoured by all fetchers (base class).
    supports_request_timeout = True
    supports_pdf = True

    @classmethod
    def get_status_icon_data(cls):
        return {
            'filename': 'basic-fetcher.svg',
            'alt': 'Using basic HTTP fetcher',
            'title': 'Using basic HTTP fetcher'
        }

    def __init__(self, proxy_override=None, custom_browser_connection_url=None, **kwargs):
        super().__init__(**kwargs)
        self.proxy_override = proxy_override
        # browser_connection_url is none because its always 'launched locally'

    def _proxies(self):
        # Allows override the proxy on a per-request basis
        # https://requests.readthedocs.io/en/latest/user/advanced/#socks
        # Should also work with `socks5://user:pass@host:port` type syntax.
        if self.proxy_override:
            return {'http': self.proxy_override, 'https': self.proxy_override, 'ftp': self.proxy_override}

        proxies = {}
        if self.system_http_proxy:
            proxies['http'] = self.system_http_proxy
        if self.system_https_proxy:
            proxies['https'] = self.system_https_proxy
        return proxies

    def _request_following_redirects(self, session, method, url, headers, body=None, timeout=None, deadline=None, stream=False):
        """One request, through the proxy of this fetcher, never to a private address (unless that is allowed).

        deadline: a time.monotonic() that all the requests together have to stay within, next to the timeout of each."""
        allow_iana_restricted = strtobool(os.getenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false'))
        proxies = self._proxies()

        # Fall back to a browser-like default User-Agent when nothing upstream set one (a browser
        # config, a per-watch header, or the fetch-time headers) - sites often block the bare
        # python-requests UA.
        if not any(k.lower() == 'user-agent' for k in headers or {}):
            from changedetectionio.model.App import DEFAULT_SETTINGS_HEADERS_USERAGENT
            headers = {**(headers or {}), 'User-Agent': os.getenv("DEFAULT_SETTINGS_HEADERS_USERAGENT", DEFAULT_SETTINGS_HEADERS_USERAGENT)}

        def hop_timeout():
            if deadline is None:
                return timeout
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("Took too long")
            return min(timeout, left) if timeout else left

        # Fresh check at fetch time, the add-time one may be long out of date.
        # Shared with every other fetch entry point, so the scheme allowlist and the
        # parser-differential rejection (GHSA-rph4-96w6-q594) stay in step here too.
        # Per-redirect-hop re-validation is done separately in the loop below.
        ok, reason = is_fetch_url_allowed(url)
        if not ok:
            raise Exception(reason)

        # Those checks do their own DNS lookup, the connection does another (DNS rebinding). Inside this
        # the address each connection really uses is the one checked. The proxy does the resolving when
        # there is one, and may itself be on the private network.
        # A proxy is the operator's own and may be private, apart from one added in Settings
        proxy_may_be_private = not self.proxy_override or getattr(self, 'proxy_may_be_private', True)
        with refuse_restricted_addresses(exempt_urls=proxies.values() if proxy_may_be_private else ()):
            r = session.request(method=method,
                                data=body,
                                url=url,
                                headers=headers,
                                timeout=hop_timeout(),
                                proxies=proxies,
                                verify=False,
                                stream=stream,
                                allow_redirects=False)

            # Why redirects are followed here, by hand, and not by the HTTP client (allow_redirects=False above
            # and below):
            #
            # 1. The HTTP client follows a redirect without anyone seeing where it goes. A public site could
            #    answer "302 Location: http://169.254.169.254/..." (or a LAN address) and the watch would
            #    fetch it (CVE-2026-27696). So each hop is read from the Location header, its address is
            #    checked like the watch's own URL, and only then requested.
            #
            # 2. Taking this over from the HTTP client also took over what it did on the way: it dropped
            #    Authorization when a redirect went to another host. It never dropped Cookie or a custom
            #    header (an API key). A watch's headers are a login for the site of its URL, so when a hop
            #    leaves that site only the headers of headers_for_another_site() go along, and they stay off
            #    for the hops after it. A redirect within the site keeps them all.
            #
            # Redirects are always followed, there is no setting for it. Every hop after the first is a GET.
            current_url = url
            hop_headers = headers
            for _ in range(10):
                if not r.is_redirect:
                    break
                location = r.headers.get('Location', '')
                redirect_url = urljoin(current_url, location)
                if not allow_iana_restricted:
                    if is_url_private_or_parser_confused(redirect_url):
                        raise Exception(f"Redirect blocked: '{redirect_url}' resolves to a private/reserved IP address "
                                        f"or contains a parser-differential payload.")
                # The watch's headers were set up for the site of its URL. Off to another one, only the ones
                # that say nothing about who is asking go along, and they stay off for the hops after it
                if hop_headers is headers and session.should_strip_auth(url, redirect_url):
                    hop_headers = headers_for_another_site(headers)
                current_url = redirect_url
                if stream:
                    r.close()
                r = session.request('GET', redirect_url,
                                    headers=hop_headers,
                                    timeout=hop_timeout(),
                                    proxies=proxies,
                                    verify=False,
                                    stream=stream,
                                    allow_redirects=False)
            else:
                raise Exception("Too many redirects")
        return r

    def fetch_url_sync(self, url, site_url, request_headers, timeout, max_bytes, read_body=True):
        """See difference_detection_processor.fetch_url()"""
        import requests
        from changedetectionio.restricted_address_guard import refusal_in

        # These URLs are written by somebody else's site: never file:// etc, also when a watch may use that, and
        # no Jinja2 (is_fetch_url_allowed() renders it). { and } are not valid in a URL, so this is the same URL
        url = str(url or '').strip().replace('{', '%7B').replace('}', '%7D')
        if urlparse(url).scheme.lower() not in ('http', 'https'):
            raise UrlFetchFailed(url=url, message="Only http:// and https:// can be fetched")

        started = time.monotonic()
        deadline = started + timeout
        with requests.Session() as session:
            if session.should_strip_auth(site_url, url):
                request_headers = headers_for_another_site(request_headers)
            try:
                with self._request_following_redirects(session=session, method='GET', url=url, headers=request_headers,
                                                       timeout=timeout, deadline=deadline, stream=True) as r:
                    response_time = round((time.monotonic() - started) * 1000)
                    content = bytearray()
                    if read_body:
                        # Counted after decompression, a small answer can be a very large one
                        for chunk in r.iter_content(chunk_size=64 * 1024):
                            content += chunk
                            if len(content) > max_bytes:
                                raise UrlFetchFailed(url=url, message=f"Larger than {max_bytes:,} bytes", too_large=True)
                            if time.monotonic() > deadline:
                                raise TimeoutError("Took too long")
                    return UrlResponse(url=r.url, status_code=r.status_code, headers=r.headers, content=bytes(content), response_time=response_time)
            except UrlFetchFailed:
                raise
            except Exception as e:
                refused = refusal_in(e)
                raise UrlFetchFailed(url=url, message=str(refused or e)) from e

    def _run_sync(self,
            url,
            timeout,
            request_headers,
            request_body,
            request_method,
            ignore_status_codes=False,
            current_include_filters=None,
            is_binary=False,
            empty_pages_are_a_change=False,
            watch_uuid=None,
            ):
        """Synchronous version of run - the original requests implementation"""

        import chardet
        import requests

        if self.browser_steps:
            raise BrowserStepsInUnsupportedFetcher(url=url)

        # Per-profile request timeout from the selected browser config overrides the caller's
        # default (requests-only; the User-Agent is already applied to request_headers upstream).
        if self.browser_config:
            timeout = self.browser_config.effective_timeout(timeout)

        proxies = self._proxies()

        session = requests.Session()
        # Cookies from plugins; the jar sends each only to its own domain, also across redirects
        for cookie in self.cookies or []:
            domain = cookie.get('domain') or urlparse(cookie.get('url') or url).hostname
            if domain and '.' not in domain and ':' not in domain:
                # How the cookie jar knows a host without a dot ('localhost', 'intranet'), it sends nothing otherwise
                domain += '.local'
            session.cookies.set(cookie['name'], cookie.get('value', ''), domain=domain,
                                path=cookie.get('path') or '/', secure=bool(cookie.get('secure')))
        if self.cookies:
            logger.debug(f"Added {len(self.cookies)} cookie(s) to the request session: "
                         f"{', '.join(c['name'] for c in self.cookies)}")

        # Configure retry adapter for low-level network errors only
        # Retries connection timeouts, read timeouts, connection resets - not HTTP status codes
        # Especially helpful in parallel test execution when servers are slow/overloaded
        # Configurable via REQUESTS_RETRY_MAX_COUNT (default: 3 attempts)
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry

        max_retries = int(os.getenv("REQUESTS_RETRY_MAX_COUNT", "6"))
        retry_strategy = Retry(
            total=max_retries,
            connect=max_retries,  # Retry connection timeouts
            read=max_retries,     # Retry read timeouts
            status=0,             # Don't retry on HTTP status codes
            backoff_factor=0.5,   # Wait 0.3s, 0.6s, 1.2s between retries
            allowed_methods=["HEAD", "GET", "OPTIONS", "POST"],
            raise_on_status=False
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        session.mount("http://", adapter)
        session.mount("https://", adapter)

        # Opt-in network recording for debugging a single watch, see Fetcher.har_record_wanted()
        # The hook sees the response of every hop, including the redirects followed by hand below
        har_responses = None
        if self.har_record_wanted(watch_uuid):
            logger.info(f"[{watch_uuid}] Recording network traffic (HAR) of this fetch")
            har_responses = []
            session.hooks['response'].append(
                lambda resp, *args, **kwargs: har_responses.append((time.time() - resp.elapsed.total_seconds(), resp)))

        if strtobool(os.getenv('ALLOW_FILE_URI', 'false')) and url.startswith('file://'):
            from requests_file import FileAdapter
            session.mount('file://', FileAdapter())

        try:
            r = self._request_following_redirects(session=session,
                                                  method=request_method,
                                                  url=url,
                                                  headers=request_headers,
                                                  body=request_body.encode('utf-8') if type(request_body) is str else request_body,
                                                  timeout=timeout)

        except Exception as e:
            msg = str(e)
            # The proxy itself (one added in Settings) turned out to be at a private address when connected to:
            # say what to do about it, not the HTTP client's connection error
            from changedetectionio.restricted_address_guard import refusal_in
            refused = refusal_in(e)
            if refused and self.proxy_override and refused.hostname.lower() == (urlparse(self.proxy_override).hostname or '').lower():
                from changedetectionio.validate_url import settings_proxy_refusal_message
                raise Exception(settings_proxy_refusal_message(getattr(self, 'proxy_name_in_settings', None))) from e
            if proxies and 'SOCKSHTTPSConnectionPool' in msg:
                msg = f"Proxy connection failed? {msg}"
            raise Exception(msg) from e
        finally:
            # Here rather than at the end, so an error status or a blocked redirect is recorded too
            if har_responses is not None:
                try:
                    from changedetectionio.content_fetchers.har_recorder import har_from_requests_responses, save_har
                    os.makedirs(self.watch_data_dir, exist_ok=True)
                    destination = save_har(self.watch_data_dir, har_from_requests_responses(har_responses, title=url))
                    logger.info(f"[{watch_uuid}] HAR record with {len(har_responses)} requests saved to {destination}")
                except Exception as e:
                    logger.error(f"[{watch_uuid}] Could not save the HAR record: {e}")

        # If the response did not tell us what encoding format to expect, Then use chardet to override what `requests` thinks.
        # For example - some sites don't tell us it's utf-8, but return utf-8 content
        # This seems to not occur when using webdriver/selenium, it seems to detect the text encoding more reliably.
        # https://github.com/psf/requests/issues/1604 good info about requests encoding detection
        if not is_binary:
            # Don't run this for PDF (and requests identified as binary) takes a _long_ time
            if not r.headers.get('content-type') or not 'charset=' in r.headers.get('content-type'):
                # For XML/RSS feeds, check the XML declaration for encoding attribute
                # This is more reliable than chardet which can misdetect UTF-8 as MacRoman
                content_type = r.headers.get('content-type', '').lower()
                if 'xml' in content_type or 'rss' in content_type:
                    # Look for <?xml version="1.0" encoding="UTF-8"?>
                    xml_encoding_match = re.search(rb'<\?xml[^>]+encoding=["\']([^"\']+)["\']', r.content[:200])
                    if xml_encoding_match:
                        r.encoding = xml_encoding_match.group(1).decode('ascii')
                    else:
                        # Default to UTF-8 for XML if no encoding found
                        r.encoding = 'utf-8'
                else:
                    # No charset in HTTP header - sniff encoding in priority order matching browsers
                    # (WHATWG encoding sniffing algorithm):
                    # 1. BOM - highest confidence, check before anything else
                    # 2. <meta charset> in first 2kb
                    # 3. chardet statistical detection - last resort
                    # See: https://github.com/dgtlmoon/changedetection.io/issues/3952
                    boms = [
                        (b'\xef\xbb\xbf', 'utf-8-sig'),
                        (b'\xff\xfe', 'utf-16-le'),
                        (b'\xfe\xff', 'utf-16-be'),
                    ]
                    bom_encoding = next((enc for bom, enc in boms if r.content.startswith(bom)), None)
                    if bom_encoding:
                        logger.info(f"URL: {url} Using encoding '{bom_encoding}' detected from BOM")
                        r.encoding = bom_encoding
                    else:
                        meta_charset_match = re.search(rb'<meta[^>]+charset\s*=\s*["\']?\s*([^"\'\s;>]+)', r.content[:2000], re.IGNORECASE)
                        if meta_charset_match:
                            encoding = meta_charset_match.group(1).decode('ascii', errors='ignore')
                            logger.info(f"URL: {url} No content-type encoding in HTTP headers - Using encoding '{encoding}' from HTML meta charset tag")
                            r.encoding = encoding
                        else:
                            encoding = chardet.detect(r.content)['encoding']
                            logger.warning(f"URL: {url} No charset in headers or meta tag, guessed encoding as '{encoding}' via chardet")
                            if encoding:
                                r.encoding = encoding

        self.headers = r.headers

        if not r.content or not len(r.content):
            logger.debug(f"Requests returned empty content for '{url}'")
            if not empty_pages_are_a_change:
                raise EmptyReply(url=url, status_code=r.status_code)
            else:
                logger.debug(f"URL {url} gave zero byte content reply with Status Code {r.status_code}, but empty_pages_are_a_change = True")

        # @todo test this
        # @todo maybe you really want to test zero-byte return pages?
        if r.status_code != 200 and not ignore_status_codes:
            # maybe check with content works?
            raise Non200ErrorCodeReceived(url=url, status_code=r.status_code, page_html=r.text)

        self.status_code = r.status_code
        if is_binary:
            # Binary files just return their checksum until we add something smarter
            self.content = hashlib.md5(r.content).hexdigest()
        else:
            self.content = r.text

        self.raw_content = r.content

        # If the content is an image, set it as screenshot for SSIM/visual comparison
        content_type = r.headers.get('content-type', '').lower()
        if 'image/' in content_type:
            self.screenshot = r.content
            logger.debug(f"Image content detected ({content_type}), set as screenshot for comparison")

    async def run(self,
                  fetch_favicon=True,
                  current_include_filters=None,
                  empty_pages_are_a_change=False,
                  ignore_status_codes=False,
                  is_binary=False,
                  request_body=None,
                  request_headers=None,
                  request_method=None,
                  screenshot_format=None,
                  timeout=None,
                  url=None,
                  watch_uuid=None,
                  ):
        """Async wrapper that runs the synchronous requests code in a thread pool"""

        loop = asyncio.get_event_loop()

        # Run the synchronous _run_sync in a thread pool to avoid blocking the event loop
        # Retry logic is handled by requests' HTTPAdapter (see _run_sync for configuration)
        await loop.run_in_executor(
            None,  # Use default ThreadPoolExecutor
            lambda: self._run_sync(
                url=url,
                timeout=timeout,
                request_headers=request_headers,
                request_body=request_body,
                request_method=request_method,
                ignore_status_codes=ignore_status_codes,
                current_include_filters=current_include_filters,
                is_binary=is_binary,
                empty_pages_are_a_change=empty_pages_are_a_change,
                watch_uuid=watch_uuid,
            )
        )

    async def quit(self, watch=None):
        # In case they switched to `requests` fetcher from something else
        # Then the screenshot could be old, in any case, it's not used here.
        # REMOVE_REQUESTS_OLD_SCREENSHOTS - Mainly used for testing
        if strtobool(os.getenv("REMOVE_REQUESTS_OLD_SCREENSHOTS", 'true')):
            screenshot = watch.get_screenshot()
            if screenshot:
                try:
                    os.unlink(screenshot)
                except Exception as e:
                    logger.warning(f"Failed to unlink screenshot: {screenshot} - {e}")


# Plugin registration for built-in fetcher
class RequestsFetcherPlugin:
    """Plugin class that registers the requests fetcher as a built-in plugin."""

    def register_content_fetcher(self):
        """Register the requests fetcher"""
        return ('html_requests', fetcher)


# Create module-level instance for plugin registration
requests_plugin = RequestsFetcherPlugin()

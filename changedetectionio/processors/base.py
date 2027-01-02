import asyncio
import hashlib

from changedetectionio.browser_steps.browser_steps import browser_steps_get_valid_steps
from changedetectionio.content_fetchers.base import Fetcher
from changedetectionio.proxy_url import redact_proxy_url
from changedetectionio.validate_url import validate_fetch_url_async
from copy import deepcopy
from abc import abstractmethod
import os
from loguru import logger

SCREENSHOT_FORMAT_JPEG = 'JPEG'
SCREENSHOT_FORMAT_PNG = 'PNG'

def request_headers_for(datastore, browser_config, watch=None):
    """The headers to send: the User-Agent of the browser config, then the watch's, the groups' and the headers files.
    Without a watch only what every watch gets."""
    from requests.structures import CaseInsensitiveDict
    from changedetectionio.jinja2_custom import JINJA2_MARKER_PATTERN, render as jinja_render
    request_headers = CaseInsensitiveDict()

    # Before the watch's own headers, so an explicit per-watch User-Agent still overrides it
    if browser_config:
        browser_config.apply_user_agent(request_headers)

    request_headers.update(watch.get('headers', {}) if watch else {})
    request_headers.update(datastore.get_all_base_headers())
    request_headers.update(datastore.get_all_headers_in_textfile_for_watch(uuid=watch.get('uuid') if watch else None))

    # https://github.com/psf/requests/issues/4525
    # Requests doesnt yet support brotli encoding, so don't put 'br' here, be totally sure that the user cannot
    # do this by accident.
    if 'Accept-Encoding' in request_headers and "br" in request_headers['Accept-Encoding']:
        request_headers['Accept-Encoding'] = request_headers['Accept-Encoding'].replace(', br', '')

    # Only render values that really contain Jinja2, so a literal like {%22 (URL-encoded JSON) is sent as-is,
    # the same rule the edit form validates with
    for header_name in request_headers:
        value = request_headers.get(header_name)
        if isinstance(value, str) and JINJA2_MARKER_PATTERN.search(value):
            request_headers.update({header_name: jinja_render(template_str=value)})
    return request_headers


def refuse_conflicting_groups(watch, datastore):
    """Several groups that decide this watch's processor, fetch method, proxy or recheck time differently: say so on
    the watch before anything is fetched, never pick one of them by the order they happen to be in"""
    from changedetectionio.model.group_settings import WatchConfigConflict, watch_check_conflict_proxy_request_timecheck
    try:
        watch_check_conflict_proxy_request_timecheck(watch.get('uuid'), datastore)
    except WatchConfigConflict as e:
        from changedetectionio.processors.exceptions import ProcessorException
        raise ProcessorException(message=e.message, url=watch.link)


class difference_detection_processor():
    browser_steps = None
    datastore = None
    fetcher = None
    screenshot = None
    watch = None
    xpath_data = None
    preferred_proxy = None
    screenshot_format = SCREENSHOT_FORMAT_JPEG
    preferred_diff_mode = None  # 'line', 'word', or None for the notification format default
    # How long call_browser() may take before the check is stopped with an error. None is the default of
    # PROCESSOR_MAX_RUNTIME_SECONDS (5 minutes), a processor that is slow by nature sets its own, 0 is no limit.
    # What call_browser() left running in a thread is not stopped by it, only no longer waited for.
    max_runtime_seconds = None
    last_raw_content_checksum = None
    worker_id = None
    # The 'item' dict this check was queued with ({'uuid': .., plus any one-shot options such as
    # 'record_har' or 'proxy'}), set by the worker and handed on to the fetcher in call_browser(). Options in
    # here apply to this one check only and are never stored on the watch.
    queued_metadata = None
    # Set up by the first fetch_url() of a check
    _url_fetcher = None

    def __init__(self, datastore, watch_uuid, worker_id=None):
        self.datastore = datastore
        self.watch_uuid = watch_uuid

        # Which async worker is driving this check, passed down to the fetcher in call_browser()
        # so it can keep per-worker browser state apart, None when we're not called from a worker
        self.worker_id = worker_id

        # Create a stable snapshot of the watch for processing
        # Why deepcopy?
        # 1. Prevents "dict changed during iteration" errors if watch is modified during processing
        # 2. Preserves Watch object with properties (.link, .is_pdf, etc.) - can't use dict()
        # 3. Safe now: Watch.__deepcopy__() shares datastore ref (no memory leak) but copies dict data
        self.watch = deepcopy(self.datastore.data['watching'].get(watch_uuid))

        # Generic fetcher that should be extended (requests, playwright etc)
        self.fetcher = Fetcher()

        # Load the last raw content checksum from file
        self.read_last_raw_content_checksum()

    def update_last_raw_content_checksum(self, checksum):
        """
        Save the raw content MD5 checksum to file.
        This is used for skip logic - avoid reprocessing if raw HTML unchanged.
        """
        if not checksum:
            return

        watch = self.datastore.data['watching'].get(self.watch_uuid)
        if not watch:
            return

        data_dir = watch.data_dir
        if not data_dir:
            return

        watch.ensure_data_dir_exists()
        checksum_file = os.path.join(data_dir, 'last-checksum.txt')

        try:
            with open(checksum_file, 'w', encoding='utf-8') as f:
                f.write(checksum)
            self.last_raw_content_checksum = checksum
        except IOError as e:
            logger.warning(f"Failed to write checksum file for {self.watch_uuid}: {e}")

    def clear_last_raw_content_checksum(self):
        """Forget the raw content checksum, so the next check is processed even when the page is unchanged."""
        self.last_raw_content_checksum = None
        watch = self.datastore.data['watching'].get(self.watch_uuid)
        if not watch or not watch.data_dir:
            return

        try:
            os.remove(os.path.join(watch.data_dir, 'last-checksum.txt'))
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.warning(f"Failed to delete checksum file for {self.watch_uuid}: {e}")

    def read_last_raw_content_checksum(self):
        """
        Read the last raw content MD5 checksum from file.
        Returns None if file doesn't exist (first run) or can't be read.
        """
        watch = self.datastore.data['watching'].get(self.watch_uuid)
        if not watch:
            self.last_raw_content_checksum = None
            return

        data_dir = watch.data_dir
        if not data_dir:
            self.last_raw_content_checksum = None
            return

        checksum_file = os.path.join(data_dir, 'last-checksum.txt')

        if not os.path.isfile(checksum_file):
            self.last_raw_content_checksum = None
            return

        try:
            with open(checksum_file, 'r', encoding='utf-8') as f:
                self.last_raw_content_checksum = f.read().strip()
        except IOError as e:
            logger.warning(f"Failed to read checksum file for {self.watch_uuid}: {e}")
            self.last_raw_content_checksum = None

    def add_watch_ui_processor_preview(self, html_content, url=None):
        """Optional Add-Watch-UI preview hook.

        Return a short human string describing what THIS processor would read off the just-fetched
        page (shown under the processor picker on /add-watch-ui, so the user can see the processor
        "works" before saving), or None for no preview. Best-effort UI sugar - the caller swallows
        exceptions and treats None/empty as "show nothing". Override in a processor to opt in; the
        default is no preview. Runs against the raw fetched HTML, so it does not need a saved watch.
        """
        return None

    async def validate_url_is_fetchable(self):
        """Pre-flight fetch gate for the regular check path (all fetchers, since they all come
        through call_browser()). The scheme/file:///private-IP rules live in
        validate_url.is_fetch_url_allowed() so that the fetch paths which do NOT come through
        here - the live Browser Steps UI, the Add Watch snapshot preview, and individual
        'Goto URL' browser steps - enforce exactly the same rules.
        """
        try:
            await validate_fetch_url_async(self.watch.link)
        except ValueError as e:
            # Re-raised as a plain Exception so it lands in the watch's last_error like every other
            # fetch failure, instead of looking like an internal type error.
            raise Exception(str(e)) from e

    def _consume_preloaded_fetch(self):
        """One-shot: if the Add Watch page parked a freshly-fetched snapshot for this
        watch (html + screenshot + xpath, see add_watch_ui/snapshot), populate self.fetcher
        from it instead of hitting the network. The marker file is deleted after use so
        every subsequent check fetches live.

        Returns True if a preload was consumed (caller should skip the network fetch).
        """
        import json, zlib

        data_dir = self.watch.data_dir
        if not data_dir:
            return False

        preload_path = os.path.join(data_dir, 'preload-fetch.json')
        if not os.path.isfile(preload_path):
            return False

        try:
            with open(preload_path, 'r', encoding='utf-8') as f:
                meta = json.load(f)
        except Exception as e:
            logger.warning(f"Could not read preloaded fetch for {self.watch.get('uuid')}: {e}")
            try:
                os.unlink(preload_path)
            except OSError:
                pass
            return False

        # Always delete first - this is one-shot regardless of what happens next.
        try:
            os.unlink(preload_path)
        except OSError:
            pass

        content = meta.get('content')
        self.fetcher.content = content
        self.fetcher.raw_content = content.encode('utf-8', errors='replace') if isinstance(content, str) else content
        self.fetcher.status_code = meta.get('status_code', 200)
        self.fetcher.headers = meta.get('headers') or {'content-type': 'text/html'}

        # Screenshot + xpath were migrated alongside in final on-disk format - reuse them.
        screenshot_path = os.path.join(data_dir, 'last-screenshot.png')
        if os.path.isfile(screenshot_path):
            with open(screenshot_path, 'rb') as f:
                self.fetcher.screenshot = f.read()

        elements_path = os.path.join(data_dir, 'elements.deflate')
        if os.path.isfile(elements_path):
            try:
                with open(elements_path, 'rb') as f:
                    self.fetcher.xpath_data = json.loads(zlib.decompress(f.read()))
            except Exception as e:
                logger.warning(f"Could not load preloaded xpath data for {self.watch.get('uuid')}: {e}")

        logger.info(f"Using preloaded Add-Watch snapshot for {self.watch.get('uuid')} - skipping network fetch")
        return True

    def _use_plugin_response(self, browser_request, empty_pages_are_a_change, ignore_status_codes):
        """Fill the fetcher from a page a plugin supplied (BrowserRequest.response), with the same
        empty-page and status-code rules the fetchers apply."""
        from changedetectionio.content_fetchers.exceptions import EmptyReply, Non200ErrorCodeReceived
        response = browser_request.response
        content = response.content or ''
        status_code = response.status_code or 200
        self.fetcher.content = content
        self.fetcher.raw_content = content.encode('utf-8') if isinstance(content, str) else content
        self.fetcher.status_code = status_code
        self.fetcher.headers = dict(response.headers or {})
        logger.debug(f"Watch {self.watch_uuid}: using the page a plugin supplied (status {status_code}), "
                     f"'{browser_request.fetcher_name}' was not run")
        if not content.strip() and not empty_pages_are_a_change:
            raise EmptyReply(url=browser_request.url, status_code=status_code)
        if status_code != 200 and not ignore_status_codes:
            raise Non200ErrorCodeReceived(url=browser_request.url, status_code=status_code, page_html=content)

    def _proxy_for_this_check(self):
        """The proxy key to fetch with: a one-shot 'proxy' this check was queued with (queued_metadata), else the
        watch's/system's. The one-shot value is only ever a key of the configured proxy list, or 'no-proxy' for a
        direct connection - never a URL, so whoever queues a check can't send it through a proxy of their own."""
        one_shot = (self.queued_metadata or {}).get('proxy')
        if one_shot == 'no-proxy':
            return None
        if one_shot:
            if one_shot in (self.datastore.proxy_list or {}):
                logger.info(f"[{self.watch_uuid}] Using proxy '{one_shot}' for this check only")
                return one_shot
            logger.warning(f"[{self.watch_uuid}] Ignoring one-shot proxy '{one_shot}', it is not a configured proxy")

        # A group that decides the proxy with one that is gone: say so on the watch, never fetch through another
        # proxy (or none) without saying
        from changedetectionio.model.group_settings import group_with_proxy_that_is_gone
        gone = group_with_proxy_that_is_gone(self.watch, self.datastore)
        if gone:
            from changedetectionio.processors.exceptions import ProcessorException
            raise ProcessorException(
                message=f"Group '{gone.group.get('title')}' tried to use proxy key '{gone.value}' "
                        f"but it doesn't exist anymore, please fix the group",
                url=self.watch.link)
        return self.datastore.get_preferred_proxy_for_watch(uuid=self.watch.get('uuid'))

    def _refuse_conflicting_groups(self):
        refuse_conflicting_groups(self.watch, self.datastore)

    def _request_headers(self, browser_config):
        return request_headers_for(self.datastore, browser_config, watch=self.watch)

    async def fetch_url(self, url, timeout=None, max_bytes=50 * 1024 * 1024, read_body=True, with_watch_fetcher=False):
        """Fetch one URL during a check, for a processor that decides itself what to fetch: a call_browser() of its own
        that needs more than the watch's URL, or something else (robots.txt of the site, the files a page lists).
        Plugin API 0.10.0+.

        With the plain HTTP client, also when the watch uses a browser (but see with_watch_fetcher). Like the watch's
        own fetch it goes through the watch's proxy and never to a private address (redirects are checked too), and it
        sends the watch's headers. To another site than the watch's go only those that don't say who is asking (no Authorization, Cookie..).
        The fetch_request_alter hook of plugins is asked for URLs on the watch's own site.

        timeout: seconds for all of it, redirects and download. Default is the request timeout from Settings
        max_bytes: refuse a bigger answer, counted after decompression
        read_body: False when only the status code matters, .content is empty then
        with_watch_fetcher: True opens it the way the watch is opened, in its browser when it has one, for pages that
            refuse anything else. Takes seconds for each. As for the watch, only the URL itself is checked for a private
            address, not where the browser is sent from there. .content is then the page as the browser has it. Not the
            watch's browser steps or JavaScript, those are for its own page. Still the plain HTTP client when the
            fetcher of the watch doesn't know the status code (Selenium)

        Returns UrlResponse: .url (after redirects), .status_code, .headers, .content (bytes), .response_time (ms until
        the server began to answer, or None). An error status is an answer like any other. Raises UrlFetchFailed when
        there was no answer, ProcessorException when the proxy or groups of the watch are not set up right, and
        BrowserConnectError when the browser itself is not there (that says nothing about the URL).
        """
        from changedetectionio.content_fetchers.requests import fetcher as requests_fetcher
        from changedetectionio.model.browser_config import DEFAULT_REQUEST_TIMEOUT_SECONDS

        # The timeout is a setting of the plain HTTP client, as is its User-Agent
        plain_config = self.datastore.browser_config_store.engine_and_config('html_requests')[2]
        timeout = timeout or plain_config.effective_timeout(DEFAULT_REQUEST_TIMEOUT_SECONDS)
        if with_watch_fetcher:
            fetcher_obj, backend_name, browser_url, browser_config, proxy_url = await self._fetcher_for_this_check()
            # (A fetch method that is gone is the plain client under its old name)
            if fetcher_obj is not requests_fetcher and fetcher_obj.supports_status_code:
                fetcher = self._new_fetcher(fetcher_obj, backend_name, browser_url, proxy_url=proxy_url, browser_config=browser_config)
                return await self._fetch_url_in_browser(fetcher, url, timeout, max_bytes, read_body)

        loop = asyncio.get_running_loop()
        if not self._url_fetcher:
            self._refuse_conflicting_groups()
            proxy_id = self._proxy_for_this_check()
            refused, checked_proxy_url, _ = await loop.run_in_executor(None, self.settings_endpoints_checked, self.datastore, proxy_id, None)
            if refused:
                from changedetectionio.processors.exceptions import ProcessorException
                raise ProcessorException(message=refused, url=self.watch.link)
            proxy_url = self._use_configured_proxy(proxy_id, checked_proxy_url, 'html_requests')
            self._url_fetcher = self._new_fetcher(requests_fetcher, 'html_requests', None, proxy_url=proxy_url,
                                                  browser_config=plain_config)

        site_url, _, request_headers = await self._request_to(url, self._url_fetcher)
        return await loop.run_in_executor(None, lambda: self._url_fetcher.fetch_url_sync(
            url=url, site_url=site_url, request_headers=request_headers, timeout=timeout,
            max_bytes=max_bytes, read_body=read_body))

    async def _request_to(self, url, fetcher):
        """(address of the watch, is `url` on another site than that, headers) for fetch_url()"""
        import requests
        from changedetectionio.content_fetchers.exceptions import UrlFetchFailed

        site_url = self.watch.link
        if site_url.lower().startswith('source:'):
            site_url = site_url[len('source:'):].strip()
        try:
            another_site = requests.Session().should_strip_auth(site_url, url)
        except ValueError as e:
            # Not a URL, such as http://[oops
            raise UrlFetchFailed(url=url, message=str(e)) from e

        request_headers = self._request_headers(fetcher.browser_config)
        if not another_site:
            from changedetectionio.pluggy_interface import apply_fetch_request_alter
            plugin_request = {
                'headers': request_headers,
                'method': 'GET',
                'body': None,
                'url': url,
                'proxy_url': fetcher.selected_proxy_url,
                'fetcher': fetcher.backend_name,
            }
            await apply_fetch_request_alter(self.watch, self.datastore, plugin_request)
            request_headers = plugin_request['headers']
        return site_url, another_site, request_headers

    async def _fetch_url_in_browser(self, fetcher, url, timeout, max_bytes, read_body):
        """fetch_url() with the browser of the watch"""
        from urllib.parse import urldefrag, urlsplit
        from requests.structures import CaseInsensitiveDict
        from changedetectionio.content_fetchers.exceptions import BrowserConnectError, UrlFetchFailed
        from changedetectionio.content_fetchers.requests import UrlResponse, headers_for_another_site

        # Written by somebody else's site, as in fetch_url_sync(): only http(s), and no Jinja2
        url = str(url or '').strip().replace('{', '%7B').replace('}', '%7D')
        _, another_site, request_headers = await self._request_to(url, fetcher)
        if urlsplit(url).scheme.lower() not in ('http', 'https'):
            raise UrlFetchFailed(url=url, message="Only http:// and https:// can be fetched")
        try:
            await validate_fetch_url_async(url)
        except ValueError as e:
            raise UrlFetchFailed(url=url, message=str(e)) from e

        # These are for the page of the watch, and its files (screenshots of the steps, HAR record) stay as they are
        fetcher.browser_steps = None
        fetcher.browser_steps_screenshot_path = None
        fetcher.webdriver_js_execute_code = None
        fetcher.watch_data_dir = None
        fetcher.navigation_wanted = True
        fetcher.navigation_only = not read_body
        try:
            await asyncio.wait_for(fetcher.run(
                current_include_filters=None,
                empty_pages_are_a_change=True,
                fetch_favicon=False,
                ignore_status_codes=True,
                is_binary=False,
                request_body=None,
                request_headers=headers_for_another_site(request_headers) if another_site else request_headers,
                request_method='GET',
                screenshot_format=self.screenshot_format,
                timeout=timeout,
                url=url,
                watch_uuid=self.watch_uuid,
            ), timeout=timeout)
        except BrowserConnectError:
            raise
        except Exception as e:
            # It can have had its answer and then not make a screenshot of it: the answer is what was asked for
            if not (fetcher.status_code or getattr(e, 'status_code', None)):
                message = "Took too long" if isinstance(e, asyncio.TimeoutError) else getattr(e, 'msg', '') or getattr(e, 'message', '') or str(e)
                raise UrlFetchFailed(url=url, message=message or type(e).__name__) from e
            fetcher.status_code = fetcher.status_code or e.status_code
        finally:
            await fetcher.quit(watch=self.watch)

        content = (fetcher.content or '') if read_body else ''
        if isinstance(content, str):
            content = content.encode('utf-8', errors='replace')
        if len(content) > max_bytes:
            raise UrlFetchFailed(url=url, message=f"Larger than {max_bytes:,} bytes", too_large=True)
        # The browser leaves the #part out
        final_url = url if not fetcher.final_url or fetcher.final_url == urldefrag(url).url else fetcher.final_url
        return UrlResponse(url=final_url, status_code=fetcher.status_code, headers=CaseInsensitiveDict(fetcher.headers or {}), content=content,
                           response_time=fetcher.response_time)

    async def _fetcher_for_this_check(self, preferred_proxy_id=None):
        """How this watch is fetched, with what its groups and plugins decide:
        (fetcher class, its name, connection URL of a custom browser, browser config, proxy URL). Raises when it is not set up right."""
        self._refuse_conflicting_groups()

        # Proxy ID "key"
        preferred_proxy_id = preferred_proxy_id if preferred_proxy_id else self._proxy_for_this_check()

        # A group that decides the fetch method with one that is gone (its plugin is no longer installed, the
        # custom browser was deleted): say so on the watch, never fetch with something else without saying
        from changedetectionio.content_fetchers import fetch_backend_exists
        from changedetectionio.pluggy_interface import resolve_fetch_route
        route = resolve_fetch_route(self.watch, self.datastore)
        decided_by = route['changed_by'].get('fetch_backend') or {}
        if decided_by.get('group_uuid') and not fetch_backend_exists(route['fetch_backend'], self.datastore):
            from changedetectionio.processors.exceptions import ProcessorException
            raise ProcessorException(
                message=f"Group '{decided_by.get('label')}' tried to use fetch method '{route['fetch_backend']}' "
                        f"but it doesn't exist, please fix the group",
                url=self.watch.link)

        # Resolve which content fetcher this watch should use. This is the single source of
        # truth (watch -> group -> system, pdf/browser_steps overrides etc);
        # the resolved backend name is stamped onto the fetcher instance below.
        from changedetectionio.content_fetchers import resolve_content_fetcher
        fetcher_obj, prefer_fetch_backend, custom_browser_connection_url, browser_config = resolve_content_fetcher(
            watch=self.watch, datastore=self.datastore)

        # A plugin may pick another fetcher for this check only (the select_fetch_backend hook)
        plugin_choice = await self._plugin_fetcher_choice(prefer_fetch_backend, failed_fetch=None, tried=())
        if plugin_choice:
            fetcher_obj, prefer_fetch_backend, custom_browser_connection_url = plugin_choice

        # A proxy or browser that was added in Settings is somebody's input like the watch URL is: not at a
        # private address, unless that is allowed. (Looks the hostname up, so not on the event loop.)
        browser_endpoint = getattr(browser_config, 'connection_url', None)
        refused, checked_proxy_url, checked_browser_url = await asyncio.get_running_loop().run_in_executor(
            None, self.settings_endpoints_checked, self.datastore, preferred_proxy_id, browser_endpoint)
        if refused:
            from changedetectionio.processors.exceptions import ProcessorException
            raise ProcessorException(message=refused, url=self.watch.link)
        # What a browser connects to itself: by the address that was checked, not by a hostname it looks up again
        if browser_endpoint:
            browser_config = browser_config.model_copy(update={'connection_url': checked_browser_url})
        proxy_url = self._use_configured_proxy(preferred_proxy_id, checked_proxy_url, prefer_fetch_backend)
        return fetcher_obj, prefer_fetch_backend, custom_browser_connection_url, browser_config, proxy_url

    def _use_configured_proxy(self, proxy_id, checked_proxy_url, backend_name):
        """Remember the proxy of this check for _new_fetcher(), returns its URL for this fetcher (None without one)"""
        self._configured_proxy = None
        if not proxy_id:
            return None
        proxy = self.datastore.proxy_list.get(proxy_id)
        self._configured_proxy = {'url': proxy.get('url'), 'checked_url': checked_proxy_url or proxy.get('url'),
                                  'from_settings': bool(proxy.get('from_settings')), 'label': proxy.get('label')}
        proxy_url = self._proxy_url_for_fetcher(proxy.get('url'), backend_name)
        logger.debug(f"Selected proxy key '{proxy_id}' as proxy URL '{redact_proxy_url(proxy_url)}' for {self.watch.link}")
        return proxy_url

    async def call_browser(self, preferred_proxy_id=None):

        url = self.watch.link

        # Scheme allowlist (file:// etc), parser-differential and private/reserved IP checks.
        await self.validate_url_is_fetchable()

        fetcher_obj, prefer_fetch_backend, custom_browser_connection_url, browser_config, proxy_url = await self._fetcher_for_this_check(preferred_proxy_id)

        request_headers = self._request_headers(browser_config)

        from changedetectionio.jinja2_custom import JINJA2_MARKER_PATTERN, render as jinja_render
        request_body = self.watch.get('body')
        if request_body and JINJA2_MARKER_PATTERN.search(request_body):
            request_body = jinja_render(template_str=request_body)

        # Everything about to go to the browser, in one place, so plugins can change any of it
        # (headers, cookies, proxy, method, body) - see changedetectionio/browser_lifecycle.py
        from changedetectionio.browser_lifecycle import (BrowserRequest, apply_browser_request_alter,
                                                         apply_browser_request_finished)
        browser_request = BrowserRequest(
            url=url,
            fetcher_name=prefer_fetch_backend,
            fetcher_class=fetcher_obj,
            browser_config=browser_config,
            headers=request_headers,
            proxy_url=proxy_url,
            method=self.watch.get('method'),
            body=request_body,
            watch_uuid=self.watch_uuid,
            purpose='check',
        )
        # Raises to stop the fetch, the plugin's message becomes the watch's error
        await apply_browser_request_alter(browser_request, watch=self.watch, datastore=self.datastore)

        # Everything a fetcher (this one, or a fallback a plugin offers) is set up with
        fetcher_setup = dict(proxy_url=browser_request.proxy_url,
                             browser_config=browser_config,
                             cookies=browser_request.cookies_for_browser())
        self.fetcher = self._new_fetcher(fetcher_obj, prefer_fetch_backend, custom_browser_connection_url, **fetcher_setup)

        # Requests timeout now lives on the plain client's browser config (FetcherConfig.timeout,
        # default DEFAULT_REQUEST_TIMEOUT_SECONDS; existing installs migrated by update_38), and the
        # requests fetcher applies that via effective_timeout(). This is only a defensive base value
        # for the unusual case where no browser config is resolved at all; browsers ignore it (they
        # use their own navigation timeouts).
        timeout = self.datastore.data['settings']['requests'].get('timeout') \
            or int(os.getenv('DEFAULT_SETTINGS_REQUESTS_TIMEOUT', 45))

        ignore_status_codes = self.watch.get('ignore_status_codes', False)

        # Requests for PDF's, images etc should be passwd the is_binary flag
        is_binary = self.watch.is_pdf

        # And here we go! call the right browser with browser-specific settings
        empty_pages_are_a_change = self.datastore.data['settings']['application'].get('empty_pages_are_a_change', False)
        fetch_error = None
        try:
            # Plugins have the last word on the request, e.g. an Authorization header (fetch_request_alter hook,
            # Plugin API 0.7.0+). It gets the request as the browser_request_alter plugins left it, and what it
            # changes goes back into it. Inside the try so a plugin failing here still gets browser_request_finished.
            from changedetectionio.pluggy_interface import apply_fetch_request_alter
            plugin_request = {
                'headers': browser_request.headers,
                'method': browser_request.method,
                'body': browser_request.body,
                'url': url,
                'proxy_url': self.fetcher.selected_proxy_url,
                'fetcher': prefer_fetch_backend,
            }
            await apply_fetch_request_alter(self.watch, self.datastore, plugin_request)
            browser_request.headers = plugin_request['headers']
            browser_request.method = plugin_request['method']
            browser_request.body = plugin_request['body']

            if browser_request.response is not None:
                # A plugin already has the page, use it instead of running the browser
                self._use_plugin_response(browser_request, empty_pages_are_a_change, ignore_status_codes)
            else:
                run_args = dict(
                    current_include_filters=self.watch.get('include_filters'),
                    empty_pages_are_a_change=empty_pages_are_a_change,
                    fetch_favicon=self.watch.favicon_is_expired() and self.datastore.data['settings']['application'].get('ui', {}).get('favicons_enabled', True),
                    ignore_status_codes=ignore_status_codes,
                    is_binary=is_binary,
                    request_body=browser_request.body,
                    request_headers=browser_request.headers,
                    request_method=browser_request.method,
                    screenshot_format=self.screenshot_format,
                    timeout=timeout,
                    url=url,
                    watch_uuid=self.watch_uuid,
                )
                from changedetectionio.content_fetchers.exceptions import checksumFromPreviousCheckWasTheSame
                # All fetchers are now async
                try:
                    await self.fetcher.run(**run_args)
                except checksumFromPreviousCheckWasTheSame:
                    # Not a failure, the page is just the same as last time
                    raise
                except Exception as failed_fetch:
                    await self._fetch_with_fallbacks(failed_fetch, prefer_fetch_backend, run_args, fetcher_setup)

                # @todo .quit here could go on close object, so we can run JS if change-detected
                await self.fetcher.quit(watch=self.watch)
        except BaseException as e:
            fetch_error = e
            raise
        finally:
            # Always, so plugins can clean up whatever they set up in browser_request_alter()
            await apply_browser_request_finished(browser_request, fetcher=self.fetcher, error=fetch_error,
                                                 watch=self.watch, datastore=self.datastore)

        # Sanitize lone surrogates - these can appear when servers return malformed/mixed-encoding
        # content that gets decoded into surrogate characters (e.g. \udcad). Without this,
        # encode('utf-8') raises UnicodeEncodeError downstream in checksums, diffs, file writes, etc.
        # Covers all fetchers (requests, playwright, puppeteer, selenium) in one place.
        # Also note: By this point we SHOULD know the original encoding so it can safely convert to utf-8 for the rest of the app.
        # See: https://github.com/dgtlmoon/changedetection.io/issues/3952

        if self.fetcher.content and isinstance(self.fetcher.content, str):
            self.fetcher.content = self.fetcher.content.encode('utf-8', errors='replace').decode('utf-8')

        # After init, call run_changedetection() which will do the actual change-detection

    async def _plugin_fetcher_choice(self, backend_name, failed_fetch, tried):
        """(fetcher_class, backend_name, custom_browser_connection_url) for the best fetcher plugins offered with
        the select_fetch_backend hook, or None to carry on with backend_name."""
        from changedetectionio.content_fetchers import get_fetcher_by_name, _log_fetcher_capabilities
        from changedetectionio.pluggy_interface import select_fetch_backends

        for choice in await select_fetch_backends(self.watch, self.datastore, backend_name,
                                                  failed_fetch=failed_fetch, tried=tried):
            fetcher_obj = get_fetcher_by_name(choice, watch=self.watch)
            if not fetcher_obj:
                logger.warning(f"Watch {self.watch.get('uuid')} - a plugin offered fetcher '{choice}', which isn't "
                               f"installed or can't fetch this watch, skipped")
                continue
            if not failed_fetch:
                logger.info(f"Watch {self.watch.get('uuid')} - a plugin chose fetcher '{choice}' instead of '{backend_name}' for this check")
            _log_fetcher_capabilities(fetcher_obj, choice, uuid=self.watch.get('uuid'))
            return fetcher_obj, choice, None
        return None

    async def _fetch_with_fallbacks(self, failed_fetch, failed_backend, run_args, fetcher_setup):
        """The fetch raised: retry with the fetchers plugins offer (select_fetch_backend hook), best first, each
        at most once, up to FETCH_FALLBACK_MAX_ATTEMPTS. Re-raises the last error when nothing (else) works."""
        from changedetectionio.content_fetchers.exceptions import checksumFromPreviousCheckWasTheSame
        max_attempts = int(os.getenv('FETCH_FALLBACK_MAX_ATTEMPTS', 3))
        tried = [failed_backend]
        for _ in range(max_attempts):
            plugin_choice = await self._plugin_fetcher_choice(failed_backend, failed_fetch=failed_fetch, tried=tried)
            if not plugin_choice:
                break
            try:
                await self.fetcher.quit(watch=self.watch)
            except Exception as e:
                logger.debug(f"Closing the '{failed_backend}' fetcher after it failed: {e}")
            fetcher_obj, backend_name, custom_browser_connection_url = plugin_choice
            logger.info(f"Watch {self.watch.get('uuid')} - '{failed_backend}' failed ({type(failed_fetch).__name__}"
                        f"{f' {failed_fetch.status_code}' if getattr(failed_fetch, 'status_code', None) else ''}), "
                        f"retrying with '{backend_name}'")
            self.fetcher = self._new_fetcher(fetcher_obj, backend_name, custom_browser_connection_url, **fetcher_setup)
            # The first fetcher of this check that failed, so a fallback knows it's one
            self.fetcher.fallback_from = tried[0]
            tried.append(backend_name)
            try:
                await self.fetcher.run(**run_args)
                return
            except checksumFromPreviousCheckWasTheSame:
                raise
            except Exception as e:
                failed_fetch, failed_backend = e, backend_name
        raise failed_fetch

    @staticmethod
    def settings_endpoints_checked(datastore, preferred_proxy_id, browser_connection_url):
        """(refusal, proxy_url, browser_connection_url) for the proxy and the browser of a check.

        refusal: why this check may not use its proxy or its browser, None when it may.
        The two URLs are what to connect to: as they were set up, or when they were added in Settings (the
        Proxies and Browsers pages) with the hostname replaced by its checked address, so that a browser (which
        does its own DNS lookup) can not be answered with some other address.

        A proxy from proxies.json and a browser from the environment are the operator's own, are very often on
        the private network, and are left as they are."""
        import socket
        from changedetectionio.restricted_address_guard import RestrictedAddressRefused, pin_to_checked_address
        from changedetectionio.validate_url import (is_settings_browser_url_allowed, is_settings_proxy_url_allowed,
                                                    settings_browser_refusal_message, settings_proxy_refusal_message,
                                                    _private_addresses_allowed_by)

        def checked(url, is_allowed, override_env, refusal_message, name):
            ok, _ = is_allowed(url)
            if not ok or _private_addresses_allowed_by(override_env):
                return (None if ok else refusal_message(name)), url
            try:
                return None, pin_to_checked_address(url)
            except RestrictedAddressRefused:
                # Public a moment ago for the check above, private now
                return refusal_message(name), url
            except (socket.gaierror, UnicodeError):
                # Does not resolve: left for the connection to fail on with its own error
                return None, url

        proxy = (datastore.proxy_list or {}).get(preferred_proxy_id) if preferred_proxy_id else None
        proxy_url = proxy.get('url') if proxy else None
        if proxy_url and proxy.get('from_settings'):
            refusal, proxy_url = checked(proxy_url, is_settings_proxy_url_allowed, 'ALLOW_PROXIES_IANA_PRIVATE',
                                         settings_proxy_refusal_message, proxy.get('label'))
            if refusal:
                return refusal, None, None
        if browser_connection_url:
            # Its name on the Browsers page, the caller only has the address
            store = getattr(datastore, 'browser_config_store', None)
            browser_name = next((b.get('label') for b in (store.all().values() if store else ())
                                 if b['browser_config'].get('connection_url') == browser_connection_url), None)
            refusal, browser_connection_url = checked(browser_connection_url, is_settings_browser_url_allowed,
                                                      'ALLOW_BROWSERS_IANA_PRIVATE', settings_browser_refusal_message,
                                                      browser_name)
            if refusal:
                return refusal, None, None
        return None, proxy_url, browser_connection_url

    @staticmethod
    def settings_endpoints_refusal(datastore, preferred_proxy_id, browser_connection_url):
        """Why this check may not use its proxy or its browser, or None when it may."""
        return difference_detection_processor.settings_endpoints_checked(
            datastore, preferred_proxy_id, browser_connection_url)[0]

    def _proxy_url_for_fetcher(self, proxy_url, backend_name):
        """The form of our own proxy's URL this fetcher gets. The plain HTTP fetcher connects to its proxy itself,
        with the address checked as it does; everything else hands the proxy to a browser: by its checked address.
        A proxy a plugin set (browser_request_alter) is left as it is."""
        configured = getattr(self, '_configured_proxy', None)
        if not configured or proxy_url not in (configured['url'], configured['checked_url']):
            return proxy_url
        return configured['url'] if backend_name == 'html_requests' else configured['checked_url']

    def _new_fetcher(self, fetcher_obj, backend_name, custom_browser_connection_url, proxy_url=None,
                     browser_config=None, cookies=None):
        """An instance of fetcher_obj set up for this watch: proxy, browser config, cookies, browser steps,
        render delay, JS to run. proxy_url and cookies are what the BrowserRequest plugins left."""
        # Applied after the plugins so none of them can undo it: an engine that reaches the web
        # through someone else's browser service handles its own egress, so our proxy must not be
        # layered on top (Fetcher.ignores_proxy_setting).
        if proxy_url and getattr(fetcher_obj, 'ignores_proxy_setting', False):
            logger.debug(f"Skipping proxy data - '{backend_name}' connects to an "
                         f"external browser service that handles its own egress.")
            proxy_url = None

        proxy_url = self._proxy_url_for_fetcher(proxy_url, backend_name)
        proxy_may_be_private = True
        proxy_name_in_settings = None
        configured = getattr(self, '_configured_proxy', None)
        if (proxy_url and configured and configured['from_settings']
                and proxy_url in (configured['url'], configured['checked_url'])):
            from changedetectionio.validate_url import settings_proxies_may_be_private
            proxy_may_be_private = settings_proxies_may_be_private()
            proxy_name_in_settings = configured['label']

        logger.debug(f"Using proxy '{redact_proxy_url(proxy_url)}' for {self.watch['uuid']}")

        # Now call the fetcher (playwright/requests/etc) with arguments that only a fetcher would need.
        # When browser_connection_url is None, it method should default to working out whats the best defaults (os env vars etc)
        fetcher = fetcher_obj(proxy_override=proxy_url,
                              custom_browser_connection_url=custom_browser_connection_url,
                              screenshot_format=self.screenshot_format,
                              worker_id=self.worker_id
                              )

        # Stamp the resolved backend name so downstream consumers (processors, plugins)
        # can read it directly instead of re-deriving it from the fetcher class name.
        fetcher.backend_name = backend_name
        # Inject the resolved per-watch browser behaviour; fetchers that read it apply what
        # they can, others ignore it. Never None so consumers can read attributes freely.
        fetcher.browser_config = browser_config
        # Cookies from plugins, scoped to the watched URL unless they name their own domain/url
        fetcher.cookies = cookies
        if cookies and not getattr(fetcher_obj, 'supports_cookies', False):
            logger.warning(f"'{backend_name}' can't set cookies, ignoring {len(cookies)} "
                           f"cookie(s) for watch {self.watch_uuid}")
        try:
            logger.debug(
                f"Watch {self.watch.get('uuid')} fetch: backend='{backend_name}' "
                f"browser_config={browser_config.model_dump(exclude={'connection_url'}) if browser_config else None}"
            )
        except Exception as e:
            logger.debug(f"Could not log browser_config: {e}")
        # and the proxy, for plugins that send their own requests for this check (fetch_request_alter hook)
        fetcher.selected_proxy_url = proxy_url
        # False: the address its proxy really connects to is checked too (a hostname can answer with a public
        # address when it is checked and a private one when it is connected to)
        fetcher.proxy_may_be_private = proxy_may_be_private
        # For saying which proxy it was when it is refused there
        fetcher.proxy_name_in_settings = proxy_name_in_settings
        fetcher.watch_data_dir = self.watch.data_dir
        fetcher.queued_metadata = self.queued_metadata

        if self.watch.has_browser_steps:
            fetcher.browser_steps = browser_steps_get_valid_steps(self.watch.get('browser_steps', []))
            fetcher.browser_steps_screenshot_path = os.path.join(self.datastore.datastore_path, self.watch.get('uuid'))

        # Configurable per-watch or global extra delay before extracting text (for webDriver types)
        system_webdriver_delay = self.datastore.data['settings']['application'].get('webdriver_delay', None)
        if self.watch.get('webdriver_delay'):
            fetcher.render_extract_delay = self.watch.get('webdriver_delay')
        elif system_webdriver_delay is not None:
            fetcher.render_extract_delay = system_webdriver_delay

        if self.watch.get('webdriver_js_execute_code') is not None and self.watch.get('webdriver_js_execute_code').strip():
            fetcher.webdriver_js_execute_code = self.watch.get('webdriver_js_execute_code')

        return fetcher

    @staticmethod
    def _resolve_watch_config_path(data_dir, filename):
        """Resolve `filename` inside `data_dir`, refusing anything that escapes it.

        Security: callers derive `filename` from watch['processor'] (see
        processors/save_processor_config), and that value is not enum-validated on every
        write path - so it must be treated as untrusted here. os.path.join() will happily
        accept '../../../../tmp/pwned', which previously escaped the watch directory and
        allowed an arbitrary-path JSON file write (and read) as the app user.

        Returns the absolute path, or None if it is not safely contained.
        """
        import os

        if not filename or filename in ('.', '..'):
            logger.error(f"Refusing unsafe watch config filename {filename!r}")
            return None

        # Must be a bare filename - no directory component, no separator of either flavour
        if filename != os.path.basename(filename) or '/' in filename or '\\' in filename:
            logger.error(f"Refusing watch config filename with a path component: {filename!r}")
            return None

        # realpath both sides so a symlink planted inside data_dir cannot redirect the write
        base = os.path.realpath(data_dir)
        filepath = os.path.realpath(os.path.join(base, filename))
        if os.path.dirname(filepath) != base:
            logger.error(f"Refusing watch config path outside the watch directory: {filepath!r}")
            return None

        return filepath

    def get_extra_watch_config(self, filename):
        """
        Read processor-specific JSON config file from watch data directory.

        Args:
            filename: Name of JSON file (e.g., "visual_ssim_score.json")

        Returns:
            dict: Parsed JSON data, or empty dict if file doesn't exist
        """
        import json
        import os

        watch = self.datastore.data['watching'].get(self.watch_uuid)
        # The watch can be deleted while its check is still running
        data_dir = watch.data_dir if watch else None

        if not data_dir:
            return {}

        filepath = self._resolve_watch_config_path(data_dir, filename)
        if not filepath:
            return {}

        if not os.path.isfile(filepath):
            return {}

        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError) as e:
            logger.warning(f"Failed to read extra watch config {filename}: {e}")
            return {}

    def update_extra_watch_config(self, filename, data, merge=True):
        """
        Write processor-specific JSON config file to watch data directory.

        Args:
            filename: Name of JSON file (e.g., "visual_ssim_score.json")
            data: Dictionary to serialize as JSON
            merge: If True, merge with existing data; if False, overwrite completely
        """
        import json
        import os

        watch = self.datastore.data['watching'].get(self.watch_uuid)
        if not watch:
            # Deleted while its check was still running, nothing to save to
            return
        data_dir = watch.data_dir

        if not data_dir:
            logger.warning(f"Cannot save extra watch config {filename}: no data_dir")
            return

        # Ensure directory exists
        watch.ensure_data_dir_exists()

        filepath = self._resolve_watch_config_path(data_dir, filename)
        if not filepath:
            return

        try:
            # If merge is enabled, read existing data first
            existing_data = {}
            if merge and os.path.isfile(filepath):
                try:
                    with open(filepath, 'r', encoding='utf-8') as f:
                        existing_data = json.load(f)
                except (json.JSONDecodeError, IOError) as e:
                    logger.warning(f"Failed to read existing config for merge: {e}")

            # Merge new data with existing
            if merge:
                existing_data.update(data)
                data_to_save = existing_data
            else:
                data_to_save = data

            # Write the data
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(data_to_save, f, indent=2)
        except IOError as e:
            logger.error(f"Failed to write extra watch config {filename}: {e}")

    def get_raw_document_checksum(self):
        checksum = None

        if self.fetcher.content:
            checksum = hashlib.md5(self.fetcher.content.encode('utf-8')).hexdigest()

        return checksum

    @abstractmethod
    def run_changedetection(self, watch, force_reprocess=False):
        update_obj = {'last_notification_error': False, 'last_error': False}
        some_data = 'xxxxx'
        update_obj["previous_md5"] = hashlib.md5(some_data.encode('utf-8')).hexdigest()
        changed_detected = False
        return changed_detected, update_obj, ''.encode('utf-8')

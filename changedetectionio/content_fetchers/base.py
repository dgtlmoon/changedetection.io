import asyncio
import os
from abc import abstractmethod
from loguru import logger
from flask_babel import lazy_gettext as _l
from pydantic import BaseModel, Field

from changedetectionio.content_fetchers import BrowserStepsStepException
from changedetectionio.strtobool import strtobool


def _capability(label=None, icon=None):
    """A FetcherCapabilities flag.

    `label` is its translatable name and `icon` a feather icon name, for the flags a user would
    choose a browser by - those are shown as chips on the /settings/browsers page (FetcherCapabilities.chips()).
    A flag with no label is internal: it only decides which browser settings apply.
    """
    return Field(default=False, json_schema_extra={'label': label, 'icon': icon})


class FetcherCapabilities(BaseModel):
    """Typed view of what a content fetcher can do.

    Single source of truth for the fetcher capability flags. The flags live as
    class attributes on each fetcher (supports_browser_steps etc); build a
    validated instance from a fetcher class with FetcherCapabilities.from_fetcher(),
    and call .model_dump() where a plain dict is expected (templates, plugin API).
    """
    # Can execute browser automation steps
    supports_browser_steps: bool = _capability(_l('Browser Steps'), 'mouse-pointer')
    # Can capture page screenshots
    supports_screenshots: bool = _capability(_l('Screenshots'), 'camera')
    # Can extract xpath element positions for visual selector
    supports_xpath_element_data: bool = _capability(_l('Visual Filter Selector'), 'crosshair')
    # Can emulate a phone/tablet (viewport, touch, mobile layout)
    supports_device_emulation: bool = _capability(_l('Mobile emulation'), 'smartphone')
    # Can block requests by resource-type / URL pattern
    supports_request_blocking: bool = _capability(_l('Block images & assets'), 'shield')
    # Can supply the original PDF bytes as raw_content
    supports_pdf: bool = _capability(_l('PDF'), 'file-text')
    # --- Internal: no label, never shown as a chip ---
    supports_browser_type: bool = _capability()         # Can choose the browser engine (chromium/firefox/webkit)
    supports_delete_created_files: bool = _capability() # Launches locally & can clean up its temp files
    supports_request_timeout: bool = _capability()      # Plain HTTP client: honours a per-profile request timeout
    supports_custom_user_agent: bool = _capability()    # Honours a per-profile User-Agent (all fetchers)
    supports_connection_url: bool = _capability()       # Connects to an endpoint named by the browser config
    supports_cookies: bool = _capability()              # Applies cookies set by plugins (BrowserRequest.cookies)
    supports_page_settings: bool = _capability()        # Honours a profile's screen size, locale and timezone

    @classmethod
    def labels(cls):
        """{flag: {'label', 'icon'}} for the user-facing flags, in declaration order."""
        return {name: field.json_schema_extra for name, field in cls.model_fields.items()
                if isinstance(field.json_schema_extra, dict) and field.json_schema_extra.get('label')}

    def chips(self):
        """The user-facing capabilities this fetcher has, as [{'flag', 'label', 'icon'}]."""
        return [{'flag': name, **meta} for name, meta in self.labels().items() if getattr(self, name)]

    @classmethod
    def from_fetcher(cls, fetcher_class):
        """Build capabilities from a fetcher class (or None -> all False)."""
        return cls(**{
            name: getattr(fetcher_class, name, False)
            for name in cls.model_fields
        })

    @property
    def is_browser(self):
        """A real browser: can screenshot / extract element positions (visual selector)."""
        return bool(self.supports_screenshots or self.supports_xpath_element_data)

    @property
    def can_host_variation(self):
        """True if this engine has per-profile behaviour worth saving as a browser config -
        a real browser (viewport/locale/…), the plain client's request timeout, or a custom
        user-agent (all fetchers). Single source of truth for the /settings/browsers 'Add variation' +
        'Edit' actions."""
        return bool(self.is_browser or self.supports_request_timeout or self.supports_custom_user_agent)


def get_playwright_bypass_csp():
    """Return whether Playwright-compatible browser contexts should bypass CSP.

    Bypassing CSP remains enabled by default for backward compatibility. Some
    remote CDP implementations do not support ``Page.setBypassCSP``; operators
    can disable the option by setting ``PLAYWRIGHT_BYPASS_CSP=false``.
    """
    return strtobool(os.getenv('PLAYWRIGHT_BYPASS_CSP', 'true'))


def manage_user_agent(headers, current_ua=''):
    """
    Basic setting of user-agent

    NOTE!!!!!! The service that does the actual Chrome fetching should handle any anti-robot techniques
    THERE ARE MANY WAYS THAT IT CAN BE DETECTED AS A ROBOT!!
    This does not take care of
    - Scraping of 'navigator' (platform, productSub, vendor, oscpu etc etc) browser object (navigator.appVersion) etc
    - TCP/IP fingerprint JA3 etc
    - Graphic rendering fingerprinting
    - Your IP being obviously in a pool of bad actors
    - Too many requests
    - Scraping of SCH-UA browser replies (thanks google!!)
    - Scraping of ServiceWorker, new window calls etc

    See https://filipvitas.medium.com/how-to-set-user-agent-header-with-puppeteer-js-and-not-fail-28c7a02165da
    Puppeteer requests https://github.com/dgtlmoon/pyppeteerstealth

    :param page:
    :param headers:
    :return:
    """
    # Ask it what the user agent is, if its obviously ChromeHeadless, switch it to the default
    ua_in_custom_headers = headers.get('User-Agent')
    if ua_in_custom_headers:
        return ua_in_custom_headers

    if not ua_in_custom_headers and current_ua:
        current_ua = current_ua.replace('HeadlessChrome', 'Chrome')
        return current_ua

    return None


def browser_address_for_logs(browser_connection_url):
    """Where the browser is, without the rest of its connection URL: the query string carries the
    access token of the browser service and the proxy of the watch."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(browser_connection_url)
        return f"{parts.scheme}://{parts.hostname}{':' + str(parts.port) if parts.port else ''}"
    except Exception:
        return '(browser address not readable)'


class Fetcher():
    # The fully-resolved concrete backend name this fetcher was chosen as
    # (e.g. 'html_requests', 'html_webdriver'). Set by resolve_content_fetcher()
    # so downstream consumers don't have to re-derive it from the class name.
    backend_name = None
    # Resolved per-watch browser behaviour (FetcherConfig), injected after construction.
    # None by default so a fetcher that never reads it is completely unaffected.
    browser_config = None
    # True for engines that reach the web through someone else's service (an external CDP
    # endpoint), where layering our own per-watch proxy on top is wrong rather than merely
    # redundant. Read by call_browser() when it decides whether to pass a proxy URL.
    ignores_proxy_setting = False

    @classmethod
    def browser_steps_connection_url(cls, browser_config=None):
        """CDP endpoint a live browser-steps / visual-selector session connects to.

        A live session is always driven with Playwright whatever the engine fetches with, so the
        default is the system driver. An engine whose browser lives somewhere else overrides this
        and answers from the watch's browser config (see external_cdp).
        """
        return os.getenv('PLAYWRIGHT_DRIVER_URL', '').strip('"')

    # Whether this fetcher is usable directly, out-of-the-box, as a built-in "browser" (has sane
    # env defaults). False means it's a *base only* - it must be configured via a browser config
    # first (e.g. html_playwright_builtin needs a browser_type chosen), so it's offered as a base
    # in the Add Browser form but NOT shown as a directly-selectable built-in browser.
    ready_to_use = True
    # Every fetcher sends an HTTP User-Agent (browsers via the request_headers channel -> the
    # browser context, the plain client directly), so all support a per-profile UA override.
    # Set here on the base so browser configs can carry a user_agent for any engine.
    supports_custom_user_agent = True
    browser_connection_is_custom = None
    browser_connection_url = None
    browser_steps = None
    browser_steps_screenshot_path = None
    content = None
    error = None
    # Set when this fetcher is a retry after another one failed (the select_fetch_backend hook): the failed one's name
    fallback_from = None
    fetcher_description = "No description"
    # Short name for browser lists, e.g. "Local Playwright: My firefox". None falls back to
    # fetcher_description (see browser_config.engine_short_description()).
    fetcher_short_description = None
    # False keeps a registered engine out of the browser lists (/settings/browsers, pickers) while it stays
    # usable, e.g. one that's only switched to by a plugin's fetch_engine_override()
    offered_as_browser = True
    # Cookies to send, set by core from BrowserRequest.cookies_for_browser() (Playwright-style
    # dicts, each with a url or a domain); only fetchers with supports_cookies apply them
    cookies = None
    headers = {}
    favicon_blob = None
    instock_data = None
    instock_data_js = ""
    # The queue 'item' dict of this check, one-shot options that apply to this fetch only (e.g. 'record_har')
    queued_metadata = None
    # Original response bytes (needed for PDF etc), fetchers that can't provide them leave this as None
    raw_content = None
    screenshot_format = None
    status_code = None
    # The watch's own directory in the datastore, for fetchers that write per-watch files
    watch_data_dir = None
    webdriver_js_execute_code = None
    worker_id = None
    xpath_data = None
    xpath_element_js = ""

    # Will be needed in the future by the VisualSelector, always get this where possible.
    screenshot = False
    system_http_proxy = os.getenv('HTTP_PROXY')
    system_https_proxy = os.getenv('HTTPS_PROXY')

    # Time ONTOP of the system defined env minimum time
    render_extract_delay = 0

    # Fetcher capability flags - subclasses should override these
    # These indicate what features the fetcher supports
    supports_browser_steps = False      # Can execute browser automation steps
    supports_screenshots = False        # Can capture page screenshots
    supports_xpath_element_data = False # Can extract xpath element positions/data for visual selector
    supports_pdf = False                # Can supply the original PDF bytes as raw_content
    supports_status_code = True         # status_code is what the server answered, not a guess

    # Screenshot element locking - prevents layout shifts during screenshot capture
    # Only needed for visual comparison (image_ssim_diff processor)
    # Locks element dimensions in the first viewport to prevent headers/ads from resizing
    lock_viewport_elements = False      # Default: disabled for performance

    def __init__(self, **kwargs):
        if kwargs and 'screenshot_format' in kwargs:
            self.screenshot_format = kwargs.get('screenshot_format')

        # Allow lock_viewport_elements to be set via kwargs
        if kwargs and 'lock_viewport_elements' in kwargs:
            self.lock_viewport_elements = kwargs.get('lock_viewport_elements')

        # Which async worker is driving this fetch, subclasses use it to keep per-worker browser
        # state (profile dirs etc) apart, stays None when we're not called from a worker
        if kwargs and 'worker_id' in kwargs:
            self.worker_id = kwargs.get('worker_id')


    @classmethod
    def get_status_icon_data(cls, browser_config=None):
        """Return data for the icon shown for this fetcher: in the watch overview, and next to
        the browser and each of its variations on the /settings/browsers page.

        This method can be overridden by subclasses to provide custom status icons.

        Args:
            browser_config: the FetcherConfig of the browser being shown, or None for the
                fetcher itself. A fetcher that can run more than one kind of browser answers
                with the one this config picks (e.g. browser_type 'firefox' -> a Firefox icon).

        Returns:
            dict or None: Dictionary with icon data:
                {
                    'filename': 'icon-name.svg',  # Icon filename
                    'alt': 'Alt text',            # Alt attribute
                    'title': 'Tooltip text',      # Title attribute
                    'style': 'height: 1em;'       # Optional inline CSS
                }
                Or None if no icon
        """
        return None

    # Set by fetch_url(). navigation_wanted: note where the browser ended and how long the server took. navigation_only:
    # and that is all, no content, screenshot..
    navigation_wanted = False
    navigation_only = False
    final_url = None
    response_time = None

    async def note_navigation(self, response):
        """response: what the browser (playwright, puppeteer) got for the page that it shows now"""
        self.final_url = response.url
        try:
            # Milliseconds until the server began to answer, as the browser measured it: without our waiting and its rendering
            self.response_time = await asyncio.wait_for(self.page.evaluate(
                "() => { const n = performance.getEntriesByType('navigation')[0];"
                " return n && n.responseStart ? Math.round(n.responseStart) : null }"), timeout=5)
        except Exception as e:
            logger.debug(f"The browser did not say how long the server took: {e}")

    def clear_content(self):
        """
        Explicitly clear all content from memory to free up heap space.
        Call this after content has been saved to disk.
        """
        self.content = None
        self.raw_content = None
        self.screenshot = None
        self.xpath_data = None
        # Keep headers and status_code as they're small

    def har_record_wanted(self, watch_uuid):
        """Record this fetch's network traffic? Asked for on this one check, or the watch is in HAR_UUID_RECORD"""
        if not self.watch_data_dir:
            return False
        if (self.queued_metadata or {}).get('record_har'):
            return True
        if not os.getenv('HAR_UUID_RECORD'):
            return False
        from changedetectionio.content_fetchers.har_recorder import har_recording_wanted
        return har_recording_wanted(watch_uuid)

    @abstractmethod
    def get_error(self):
        return self.error

    @abstractmethod
    async def run(self,
                  fetch_favicon=True,
                  current_include_filters=None,
                  empty_pages_are_a_change=False,
                  ignore_status_codes=False,
                  is_binary=False,
                  request_body=None,
                  request_headers=None,
                  request_method=None,
                  timeout=None,
                  url=None,
                  watch_uuid=None,
                  ):
        # Should set self.error, self.status_code and self.content
        pass

    @abstractmethod
    async def quit(self, watch=None):
        return

    @abstractmethod
    def get_last_status_code(self):
        return self.status_code

    @abstractmethod
    def screenshot_step(self, step_n):
        if self.browser_steps_screenshot_path and not os.path.isdir(self.browser_steps_screenshot_path):
            logger.debug(f"> Creating data dir {self.browser_steps_screenshot_path}")
            os.mkdir(self.browser_steps_screenshot_path)
        return None

    @abstractmethod
    # Return true/false if this checker is ready to run, in the case it needs todo some special config check etc
    def is_ready(self):
        return True

    def get_all_headers(self):
        """
        Get all headers but ensure all keys are lowercase
        :return:
        """
        return {k.lower(): v for k, v in self.headers.items()}

    async def iterate_browser_steps(self, start_url=None):
        from changedetectionio.browser_steps.browser_steps import steppable_browser_interface, browser_steps_get_valid_steps
        from playwright._impl._errors import TimeoutError, Error
        from changedetectionio.jinja2_custom import JINJA2_MARKER_PATTERN, render as jinja_render
        step_n = 0

        if self.browser_steps:
            interface = steppable_browser_interface(start_url=start_url)
            interface.page = self.page
            valid_steps = browser_steps_get_valid_steps(self.browser_steps)

            for step in valid_steps:
                step_n += 1
                logger.debug(f">> Iterating check - browser Step n {step_n} - {step['operation']}...")
                await self.screenshot_step("before-" + str(step_n))
                await self.save_step_html("before-" + str(step_n))

                try:
                    optional_value = step['optional_value']
                    selector = step['selector']
                    # Support for jinja2 template in step values, with date module added
                    if JINJA2_MARKER_PATTERN.search(step['optional_value']):
                        optional_value = jinja_render(template_str=step['optional_value'])
                    if JINJA2_MARKER_PATTERN.search(step['selector']):
                        selector = jinja_render(template_str=step['selector'])

                    await getattr(interface, "call_action")(action_name=step['operation'],
                                                      selector=selector,
                                                      optional_value=optional_value)
                    await self.screenshot_step(step_n)
                    await self.save_step_html(step_n)
                except (Error, TimeoutError, ValueError) as e:
                    # ValueError is what validate_fetch_url_async() raises when a step's URL is
                    # refused (file://, private IP, bad scheme) - report it against the offending
                    # step number like any other step failure, rather than failing the whole watch
                    # with an opaque error.
                    logger.debug(str(e))
                    # Stop processing here
                    raise BrowserStepsStepException(step_n=step_n, original_e=e)

    # It's always good to reset these
    def delete_browser_steps_screenshots(self):
        import glob
        if self.browser_steps_screenshot_path is not None:
            dest = os.path.join(self.browser_steps_screenshot_path, 'step_*.jpeg')
            files = glob.glob(dest)
            for f in files:
                if os.path.isfile(f):
                    os.unlink(f)

    def save_step_html(self, step_n):
        if self.browser_steps_screenshot_path and not os.path.isdir(self.browser_steps_screenshot_path):
            logger.debug(f"> Creating data dir {self.browser_steps_screenshot_path}")
            os.mkdir(self.browser_steps_screenshot_path)
        pass

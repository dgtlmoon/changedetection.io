import sys
from changedetectionio.strtobool import strtobool
from loguru import logger
from changedetectionio.content_fetchers.exceptions import BrowserStepsStepException  # noqa: F401
import os

# Visual Selector scraper - 'Button' is there because some sites have <button>OUT OF STOCK</button>.
visualselector_xpath_selectors = 'div,span,form,table,tbody,tr,td,a,p,ul,li,h1,h2,h3,h4,header,footer,section,article,aside,details,main,nav,section,summary,button'

# Import hookimpl from centralized pluggy interface
from changedetectionio.pluggy_interface import hookimpl  # noqa: F401

SCREENSHOT_MAX_HEIGHT_DEFAULT = 20000
SCREENSHOT_DEFAULT_QUALITY = 40

# Maximum total height for the final image (When in stitch mode).
# We limit this to 16000px due to the huge amount of RAM that was being used
# Example: 16000 × 1400 × 3 = 67,200,000 bytes ≈ 64.1 MB (not including buffers in PIL etc)
SCREENSHOT_MAX_TOTAL_HEIGHT = int(os.getenv("SCREENSHOT_MAX_HEIGHT", SCREENSHOT_MAX_HEIGHT_DEFAULT))

# The size at which we will switch to stitching method, when below this (and
# MAX_TOTAL_HEIGHT which can be set by a user) we will use the default
# screenshot method.
# Increased from 8000 to 10000 for better performance (fewer chunks = faster)
# Most modern GPUs support 16384x16384 textures, so 1280x10000 is safe
SCREENSHOT_SIZE_STITCH_THRESHOLD = int(os.getenv("SCREENSHOT_CHUNK_HEIGHT", 10000))

# available_fetchers() will scan this implementation looking for anything starting with html_
# this information is used in the form selections
from changedetectionio.content_fetchers.requests import fetcher as html_requests  # noqa: F401


import importlib.resources
XPATH_ELEMENT_JS = importlib.resources.files("changedetectionio.content_fetchers.res").joinpath('xpath_element_scraper.js').read_text(encoding='utf-8')
INSTOCK_DATA_JS = importlib.resources.files("changedetectionio.content_fetchers.res").joinpath('stock-not-in-stock.js').read_text(encoding='utf-8')
FAVICON_FETCHER_JS = importlib.resources.files("changedetectionio.content_fetchers.res").joinpath('favicon-fetcher.js').read_text(encoding='utf-8')


def available_fetchers():
    # See the if statement at the bottom of this file for how we switch between playwright and webdriver
    import inspect
    p = []

    # Get built-in fetchers (but skip plugin fetchers that were added via setattr)
    for name, obj in inspect.getmembers(sys.modules[__name__], inspect.isclass):
        if inspect.isclass(obj):
            # @todo html_ is maybe better as fetcher_ or something
            # In this case, make sure to edit the default one in store.py and fetch_site_status.py
            if name.startswith('html_'):
                # Skip plugin fetchers that were already registered
                if name not in _plugin_fetchers and getattr(obj, 'offered_as_browser', True):
                    t = tuple([name, obj.fetcher_description])
                    p.append(t)

    # Get plugin fetchers from cache (already loaded at module init)
    for name, fetcher_class in _plugin_fetchers.items():
        if not getattr(fetcher_class, 'offered_as_browser', True):
            continue
        if hasattr(fetcher_class, 'fetcher_description'):
            t = tuple([name, fetcher_class.fetcher_description])
            p.append(t)
        else:
            logger.warning(f"Plugin fetcher '{name}' does not have fetcher_description attribute")

    return p


def get_plugin_fetchers():
    """Load and return all plugin fetchers from the centralized plugin manager."""
    from changedetectionio.pluggy_interface import plugin_manager

    fetchers = {}
    try:
        # Call the register_content_fetcher hook from all registered plugins
        results = plugin_manager.hook.register_content_fetcher()
        for result in results:
            if result:
                name, fetcher_class = result
                fetchers[name] = fetcher_class
                # Register in current module so hasattr() checks work
                setattr(sys.modules[__name__], name, fetcher_class)
                logger.info(f"Registered plugin fetcher: {name} - {getattr(fetcher_class, 'fetcher_description', 'No description')}")
    except Exception as e:
        logger.error(f"Error loading plugin fetchers: {e}")

    return fetchers


# Initialize plugins at module load time
_plugin_fetchers = get_plugin_fetchers()


def _log_fetcher_capabilities(fetcher_class, backend_name, uuid=None):
    """logger.info the capabilities of a resolved content fetcher class.

    Returns the FetcherCapabilities instance so callers can reuse it.
    """
    from changedetectionio.content_fetchers.base import FetcherCapabilities
    caps = FetcherCapabilities.from_fetcher(fetcher_class)
    logger.info(
        f"Content fetcher '{backend_name}' ({getattr(fetcher_class, 'fetcher_description', 'No description')})"
        f"{f' for watch {uuid}' if uuid else ''} - capabilities: "
        f"browser_steps={caps.supports_browser_steps}, "
        f"screenshots={caps.supports_screenshots}, "
        f"xpath_element_data={caps.supports_xpath_element_data}, "
        f"pdf={caps.supports_pdf}"
    )
    return caps


def get_fetcher_by_name(backend_name, watch=None):
    """The fetcher class registered as `backend_name` ('html_requests', a plugin's 'html_...'), or None when
    there isn't one, or when `watch` is a PDF watch and this fetcher can't supply the original PDF."""
    import inspect
    if not backend_name or not backend_name.startswith('html_'):
        return None
    fetcher_obj = getattr(sys.modules[__name__], backend_name, None)
    if not inspect.isclass(fetcher_obj):
        return None
    if watch is not None and getattr(watch, 'is_pdf', False) and not getattr(fetcher_obj, 'supports_pdf', False):
        return None
    return fetcher_obj


def fetch_backend_exists(backend_name, datastore):
    """False for a fetch method that was removed: a fetcher whose plugin is no longer installed, a saved browser
    that was deleted. 'system' and empty are not a fetch method, so they exist."""
    if not backend_name or backend_name == 'system':
        return True
    store = getattr(datastore, 'browser_config_store', None)
    if store is not None and store.get(backend_name):
        return True
    return get_fetcher_by_name(backend_name) is not None


def resolve_content_fetcher(watch, datastore):
    """Build the concrete content-fetcher class + config for a watch.

    *Which* browser/engine is selected is owned by the Watch model (watch.get_fetch_backend:
    what its groups / a plugin decide for it, its own choice, 'system' ->
    global Default browser, PDF). This function takes that
    resolved selector and turns it into a fetcher instance, collapsing the special forms:
      - a user browser-config id    -> its base_fetcher engine + its FetcherConfig
      - html_webdriver + browser_steps -> playwright override (puppeteer steps incomplete)
      - a deleted browser-config id -> raises BrowserConfigDoesntExist

    Returns:
        tuple: (fetcher_class, backend_name, custom_browser_connection_url, browser_config)
        where `backend_name` is the fully-resolved concrete backend name the caller should
        stamp onto the fetcher instance as `.backend_name`, and `browser_config` is the
        resolved FetcherConfig to inject as `.browser_config`.
    """
    this_module = sys.modules[__name__]
    from changedetectionio.model.browser_config import FetcherConfig, BrowserConfigDoesntExist

    # Default behaviour = empty config (built-in engines / system default).
    browser_config = FetcherConfig()

    # THE single resolved selector for this watch (groups / watch / 'system' -> global
    # default / PDF) - the Watch owns this chain so every codepath agrees. The value is a
    # built-in engine name or the stable id of a user browser config.
    selected = watch.get_fetch_backend

    store = getattr(datastore, 'browser_config_store', None)
    if store is not None:
        entry, prefer_fetch_backend, browser_config = store.engine_and_config(selected)
    else:
        entry, prefer_fetch_backend = None, selected
    if entry is None:
        # Not a stored browser config, so the only valid value left is an engine name ('html_...').
        # One that isn't installed (its plugin was removed) gets the plain client below. Anything else
        # is a reference to a browser config that has been deleted - fail loudly instead of silently
        # defaulting.
        if selected and selected != 'system' and not selected.startswith('html_') and not hasattr(this_module, selected):
            raise BrowserConfigDoesntExist(config_id=selected, uuid=watch.get('uuid'))
        prefer_fetch_backend = selected

    # A plugin may fetch this watch with another engine (e.g. a challenge solver after a block);
    # that engine runs with its defaults, not the settings of the browser it replaces
    from changedetectionio.plugin_settings import apply_fetch_engine_override
    overridden = apply_fetch_engine_override(watch, prefer_fetch_backend)
    if overridden != prefer_fetch_backend:
        logger.info(f"Watch {watch.get('uuid')}: a plugin switched the engine '{prefer_fetch_backend}' -> '{overridden}'")
        prefer_fetch_backend = overridden
        browser_config = FetcherConfig()

    # An external browser's endpoint lives on its browser config (FetcherConfig.connection_url,
    # read at connect time by html_external_cdp), not in a per-fetcher constructor argument -
    # which is what the old 'extra_browser_<name>' selector needed this hook for.
    custom_browser_connection_url = None

    # Grab the right kind of 'fetcher' class (playwright, requests, plugin-provided, etc)
    # Only a fetcher class counts. A module or a function of this package answers to its name too
    # ('playwright', 'requests', 'strtobool', ...) and called as a fetcher it is a TypeError in the worker.
    fetcher_obj = get_fetcher_by_name(prefer_fetch_backend)
    if fetcher_obj is None:
        # What it referenced doesn't exist. Falling back to the plain client keeps the check
        # running, but it fetches with something other than what the watch asked for - so say so
        # rather than letting a browser watch quietly become a plaintext one.
        logger.warning(f"Fetcher '{prefer_fetch_backend}' is not available in this install - "
                       f"falling back to html_requests for watch {watch.get('uuid')}")
        fetcher_obj = getattr(this_module, "html_requests")
    elif prefer_fetch_backend == 'html_webdriver' and getattr(watch, 'has_browser_steps', False):
        # @todo TEMPORARY HACK - SWITCH BACK TO PLAYWRIGHT FOR BROWSERSTEPS
        # This is never supported in selenium anyway
        logger.warning(
            "Using playwright fetcher override for possible puppeteer request in browsersteps, "
            "because puppetteer:browser steps is incomplete.")
        from changedetectionio.content_fetchers.playwright import fetcher as playwright_fetcher
        fetcher_obj = playwright_fetcher

    # Browsers show a PDF in their built-in viewer, only some fetchers can get the original PDF out of it
    # @todo https://github.com/dgtlmoon/changedetection.io/issues/2019
    #
    # Watch.get_fetch_backend already made this call on the SELECTOR (so a PDF watch keeps a
    # browser that can supply the PDF); this is the same question asked of the CLASS, which is the
    # only place that sees the browser-steps playwright override applied just above.
    if getattr(watch, 'is_pdf', False) and not getattr(fetcher_obj, 'supports_pdf', False):
        logger.warning(
            f"Watch {watch.get('uuid')} is_pdf detected (content-type/url) - forcing the "
            f"'html_requests' fetcher because '{prefer_fetch_backend}' can't supply the original PDF."
        )
        prefer_fetch_backend = "html_requests"
        fetcher_obj = getattr(this_module, "html_requests")
        # Swap the injected profile too: the plain client's own browser config owns its request
        # timeout / User-Agent, and carrying the browser's profile over would apply a browser
        # viewport and navigation timeout to a plain HTTP fetch.
        if store is not None:
            _entry, _engine, browser_config = store.engine_and_config("html_requests")

    _log_fetcher_capabilities(fetcher_obj, prefer_fetch_backend, uuid=watch.get('uuid'))

    return fetcher_obj, prefer_fetch_backend, custom_browser_connection_url, browser_config


# Decide which is the 'real' HTML webdriver, this is more a system wide config
# rather than site-specific.
use_playwright_as_chrome_fetcher = os.getenv('PLAYWRIGHT_DRIVER_URL', False)
if use_playwright_as_chrome_fetcher:
    # @note - For now, browser steps always uses playwright
    if not strtobool(os.getenv('FAST_PUPPETEER_CHROME_FETCHER', 'False')):
        logger.debug('Using Playwright library as fetcher')
        from .playwright import fetcher as html_webdriver
    else:
        logger.debug('Using direct Python Puppeteer library as fetcher')
        from .puppeteer import fetcher as html_webdriver

else:
    logger.debug("Falling back to selenium as fetcher")
    from .webdriver_selenium import fetcher as html_webdriver


# Register built-in fetchers as plugins after all imports are complete
from changedetectionio.pluggy_interface import register_builtin_fetchers
register_builtin_fetchers()


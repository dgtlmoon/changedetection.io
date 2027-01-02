"""
Watch domain model for change detection monitoring.

ARCHITECTURE NOTE: Configuration Override Hierarchy
===================================================

This module implements Watch objects that inherit from dict (technical debt).
The dream architecture would use Pydantic for:

1. CHAIN RESOLUTION (Watch → Tag → Global Settings)
   - Current: Manual resolution scattered across codebase
   - Future: @computed_field properties with automatic resolution
   - Examples: resolved_fetch_backend, resolved_restock_settings, etc.

2. DATABASE BACKEND ABSTRACTION
   - Current: Domain model tightly coupled to file-based JSON storage
   - Future: Domain model (Pydantic) separate from persistence layer
   - Enables: Easy migration to PostgreSQL, MongoDB, etc.

3. TYPE SAFETY & VALIDATION
   - Current: Dict access with no compile-time checks
   - Future: Type hints, IDE autocomplete, validation at boundaries

See class model docstring for detailed explanation and examples.
See: processors/restock_diff/processor.py:184-192 for manual resolution example
"""

from blinker import signal
from changedetectionio.validate_url import is_safe_valid_url

from changedetectionio.strtobool import strtobool
from changedetectionio.jinja2_custom import JINJA2_MARKER_PATTERN, needs_process, render as jinja_render
from changedetectionio import gc_debounce
from changedetectionio.processors import is_plain_processor_name
from . import watch_base
from .persistence import EntityPersistenceMixin
import hashlib
import os
import re
import time
from pathlib import Path
from loguru import logger

from .. import jinja2_custom as safe_jinja
from ..html_tools import TRANSLATE_WHITESPACE_TABLE

FAVICON_RESAVE_THRESHOLD_SECONDS=86400
BROTLI_COMPRESS_SIZE_THRESHOLD = int(os.getenv('SNAPSHOT_BROTLI_COMPRESSION_THRESHOLD', 1024*20))
# History index keys are unix timestamps; 20 digits is past nanoseconds and far below where int() refuses a string
HISTORY_KEY_MAX_DIGITS = 20

# Module-level favicon filename cache: data_dir → basename (or None)
# Keyed by data_dir so it survives Watch object recreation, deepcopy, and concurrent requests.
# Invalidated explicitly when the favicon is saved or the watch history is cleared.
_FAVICON_FILENAME_CACHE: dict = {}
# Held while looking a favicon up and while forgetting one, so a lookup that globbed before a save can't store its
# stale "no favicon" after the save cleared the cache
import threading as _threading
_FAVICON_FILENAME_LOCK = _threading.Lock()
_MISSING = object()


def _forget_favicon_filename(data_dir):
    with _FAVICON_FILENAME_LOCK:
        _FAVICON_FILENAME_CACHE.pop(data_dir, None)

minimum_seconds_recheck_time = int(os.getenv('MINIMUM_SECONDS_RECHECK_TIME', 3))
mtable = {'seconds': 1, 'minutes': 60, 'hours': 3600, 'days': 86400, 'weeks': 86400 * 7}


# What is_safe_valid_url() goes by apart from the URL itself, the one tuple for every watch while it stays the same
_url_rules_now = None
# How long the link of a watch is kept when its URL has a template that is rendered in a process of its own
ISOLATED_LINK_SECONDS = 60


def _url_rules():
    global _url_rules_now
    rules = (os.getenv('ALLOW_FILE_URI'), os.getenv('SAFE_PROTOCOL_REGEX'), os.getenv('BLOCK_SIMPLEHOSTS'))
    if rules != _url_rules_now:
        _url_rules_now = rules
    return _url_rules_now


def time_between_check_to_seconds(value):
    """A time_between_check dict ({'weeks': .., 'days': .., 'hours': .., 'minutes': .., 'seconds': ..}, any part
    may be missing or None) as seconds."""
    return sum((value or {}).get(m) * n for m, n in mtable.items() if (value or {}).get(m))


def validate_time_between_check_required(json_data):
    """
    Validate that at least one time interval is specified when not using default settings.
    Returns None if valid, or error message string if invalid.
    Defaults to using global settings if time_between_check_use_default is not provided.
    """
    # Default to using global settings if not specified
    use_default = json_data.get('time_between_check_use_default', True)

    # If using default settings, no validation needed
    if use_default:
        return None

    # If not using defaults, check if time_between_check exists and has at least one non-zero value
    time_check = json_data.get('time_between_check')
    if not time_check:
        # No time_between_check provided and not using defaults - this is an error
        return "At least one time interval (weeks, days, hours, minutes, or seconds) must be specified when not using global settings."

    # time_between_check exists, check if it has at least one non-zero value
    if any([
        (time_check.get('weeks') or 0) > 0,
        (time_check.get('days') or 0) > 0,
        (time_check.get('hours') or 0) > 0,
        (time_check.get('minutes') or 0) > 0,
        (time_check.get('seconds') or 0) > 0
    ]):
        return None

    # time_between_check exists but all values are 0 or empty - this is an error
    return "At least one time interval (weeks, days, hours, minutes, or seconds) must be specified when not using global settings."


def _brotli_save(contents, filepath, mode=None, fallback_uncompressed=False):
    """
    Save compressed data using native brotli with streaming compression.
    Uses chunked compression to minimize peak memory usage and malloc_trim()
    to force release of C-level memory back to the OS.

    Args:
        contents: data to compress (str or bytes)
        filepath: destination file path
        mode: brotli compression mode (e.g., brotli.MODE_TEXT)
        fallback_uncompressed: if True, save uncompressed on failure; if False, raise exception

    Returns:
        str: actual filepath saved (may differ from input if fallback used)

    Raises:
        Exception: if compression fails and fallback_uncompressed is False
    """
    import brotli
    import ctypes

    # Ensure contents are bytes
    if isinstance(contents, str):
        contents = contents.encode('utf-8')

    try:
        original_size = len(contents)
        logger.debug(f"Starting brotli streaming compression of {original_size} bytes.")

        # Create streaming compressor
        compressor = brotli.Compressor(quality=6, mode=mode if mode is not None else brotli.MODE_GENERIC)

        # Stream compress in chunks to minimize memory usage
        chunk_size = 65536  # 64KB chunks
        total_compressed_size = 0

        with open(filepath, 'wb') as f:
            # Process data in chunks
            offset = 0
            while offset < len(contents):
                chunk = contents[offset:offset + chunk_size]
                compressed_chunk = compressor.process(chunk)
                if compressed_chunk:
                    f.write(compressed_chunk)
                    total_compressed_size += len(compressed_chunk)
                offset += chunk_size

            # Finalize compression - critical for proper cleanup
            final_chunk = compressor.finish()
            if final_chunk:
                f.write(final_chunk)
                total_compressed_size += len(final_chunk)

        logger.debug(f"Finished brotli compression - From {original_size} to {total_compressed_size} bytes.")

        # Cleanup: drop the compressor, then force C-level memory back to the OS.
        #
        # There is deliberately no gc.collect() here. brotli.Compressor is not gc-tracked,
        # so the collector can never reclaim it - `del` frees it immediately by refcount.
        # Measured over 60 x 2.2MB compressions, RSS growth was:
        #
        #   neither              +0.9MB
        #   gc.collect() only    +0.2MB
        #   malloc_trim() only   +0.0MB   <- does all of the work
        #   both (previous)      +0.0MB   <- the collect contributed nothing
        #
        # malloc_trim below is the load-bearing line: brotli's retention is glibc holding
        # freed arenas, which only a trim returns. The collect cost ~31ms of stop-the-world
        # per snapshot save for no reclamation.
        del compressor

        # Force release of C-level memory back to OS (since brotli is a C library)
        try:
            ctypes.CDLL('libc.so.6').malloc_trim(0)
        except Exception:
            pass  # malloc_trim not available on all systems (e.g., macOS)

        return filepath

    except Exception as e:
        logger.error(f"Brotli compression error: {e}")

        # Compression failed
        if fallback_uncompressed:
            logger.warning(f"Brotli compression failed for {filepath}, saving uncompressed")
            fallback_path = filepath.replace('.br', '')
            with open(fallback_path, 'wb') as f:
                f.write(contents)
            return fallback_path
        else:
            raise Exception(f"Brotli compression failed for {filepath}: {e}")


class model(EntityPersistenceMixin, watch_base):
    """
    Watch domain model for monitoring URL changes.

    Inherits from watch_base (which inherits dict) - see watch_base docstring for field documentation.

    ## Configuration Override Hierarchy (Chain Resolution)

    The dream architecture uses a 3-level resolution chain:
        Watch settings → Tag/Group settings → Global settings

    Current implementation is MANUAL (see processor.py:184-192 for example):
        - Processors manually check watch.get('field')
        - Then loop through watch.tags to find first tag with overrides_watch=True
        - Finally fall back to datastore['settings']['application']['field']

    FUTURE: Pydantic-based chain resolution would enable:

        ```python
        # Instead of manual resolution in every processor:
        restock_settings = watch.get('restock_settings', {})
        for tag_uuid in watch.get('tags'):
            tag = datastore['settings']['application']['tags'][tag_uuid]
            if tag.get('overrides_watch'):
                restock_settings = tag.get('restock_settings', {})
                break

        # Clean computed properties with automatic resolution:
        @computed_field
        def resolved_restock_settings(self) -> dict:
            if self.restock_settings:
                return self.restock_settings
            for tag_uuid in self.tags:
                tag = self._datastore.get_tag(tag_uuid)
                if tag.overrides_watch and tag.restock_settings:
                    return tag.restock_settings
            return self._datastore.settings.restock_settings or {}

        # Usage: watch.resolved_restock_settings (automatic, type-safe, tested once)
        ```

    Benefits of Pydantic migration:
        1. Single source of truth for resolution logic (not scattered across processors)
        2. Type safety + IDE autocomplete (watch.resolved_fetch_backend vs dict navigation)
        3. Database backend abstraction (domain model separate from persistence)
        4. Automatic validation at boundaries
        5. Self-documenting via type hints
        6. Easy to test resolution independently

    Resolution chain examples that would benefit:
        - fetch_backend: watch → tag → global (see get_fetch_backend property)
        - notification_urls: watch → tag → global
        - time_between_check: watch → global (see threshold_seconds)
        - restock_settings: watch → tag (see processors/restock_diff/processor.py:184-192)
        - history_snapshot_max_length: watch → global (see save_history_blob:550-556)
        - All processor_config_* settings could use tag overrides

    ## Database Backend Abstraction with Pydantic

    Current: Watch inherits dict, tightly coupled to file-based JSON storage
    Future: Domain model (Watch) separate from persistence layer

        ```python
        # Domain model (database-agnostic)
        class Watch(BaseModel):
            uuid: str
            url: str
            # ... validation, business logic

        # Pluggable backends
        class DataStoreBackend(ABC):
            def save_watch(self, watch: Watch): ...
            def load_watch(self, uuid: str) -> Watch: ...

        # Implementations: FileBackend, MongoBackend, PostgresBackend, etc.
        ```

    This would enable:
        - Easy migration between storage backends (file → postgres → mongodb)
        - Pydantic handles serialization/deserialization automatically
        - Domain logic stays clean (no storage concerns in Watch methods)

    ## Migration Path

    Given existing codebase, incremental migration recommended:
        1. Create Pydantic models alongside existing dict-based models
        2. Add .to_pydantic() / .from_pydantic() bridge methods
        3. Gradually migrate code to use Pydantic models
        4. Remove dict inheritance once migration complete

    See: watch_base docstring for technical debt discussion
    See: processors/restock_diff/processor.py:184-192 for manual resolution example
    See: Watch.py:550-556 for nested dict navigation that would become watch.resolved_*
    """
    __newest_history_key = None
    __history_n = 0
    # The history index the two above are of, another processor has another one
    __history_index_read = None
    # (url, _url_rules(), link) of the last URL without a template in it that _resolve_link() was asked for, see there
    __plain_link = None
    # {url: (until, _url_rules(), link)} of URLs with a template that is rendered in a process of its own, see _resolve_link()
    __isolated_links = None
    jitter_seconds = 0

    def __init__(self, *arg, **kw):
        # Validate __datastore before calling parent (Watch requires it)
        if not kw.get('__datastore'):
            raise ValueError("Watch object requires '__datastore' reference - cannot access global settings without it")

        # Parent class (watch_base) handles __datastore and __datastore_path
        super(model, self).__init__(*arg, **kw)

        if kw.get('default'):
            self.update(kw['default'])
            del kw['default']

        if self.get('default'):
            del self['default']

        # restock is persisted as a plain dict; rehydrate it into the Restock model
        # so callers always get its helpers (get_price_change_percent, etc.) and
        # never just a dict. Lazy import avoids a model<->processor import cycle.
        if self.get('restock') is not None:
            from changedetectionio.processors.restock_diff import Restock
            if not isinstance(self['restock'], Restock):
                self['restock'] = Restock(self['restock'])

        # Be sure the cached timestamp is ready
        bump = self.history

    def update(self, *args, **kwargs):
        """Clear the saved favicon when the URL changes, so the next check fetches the new site's icon.

        Both the UI edit form and the API save through update(). Only a change from a non-empty URL
        counts - a fresh object starts with url '' and is filled from storage via update() on every
        load, which must not wipe the favicon.
        """
        old_url = (self.get('url') or '').strip()
        super().update(*args, **kwargs)
        new_url = (self.get('url') or '').strip()
        if old_url and new_url != old_url:
            logger.debug(f"UUID: {self.get('uuid')} URL changed from '{old_url}' to '{new_url}', clearing favicon")
            self.clear_favicon()

    # Note: __deepcopy__, __getstate__, and __setstate__ are inherited from watch_base
    # This prevents memory leaks by sharing __datastore reference instead of copying it

    @property
    def viewed(self):
        # Don't return viewed when last_viewed is 0 and newest_key is 0
        if int(self['last_viewed']) and int(self['last_viewed']) >= int(self.newest_history_key) :
            return True

        return False

    @property
    def has_unviewed(self):
        return int(self.newest_history_key) > int(self['last_viewed']) and self.__history_n >= 2

    def _resolve_link(self, url, flash_on_template_error=True):
        """_resolve_link_now(), kept for a minute when the URL has a template that needs a process (a loop, a macro..):
        a page of the watch list asks for the link of every watch a few times, with 0.06 seconds for each render."""
        if not isinstance(url, str) or not JINJA2_MARKER_PATTERN.search(url) or not needs_process(url):
            return self._resolve_link_now(url, flash_on_template_error)
        now, rules = time.monotonic(), _url_rules()
        kept = {u: k for u, k in (self.__isolated_links or {}).items() if k[0] > now and k[1] == rules}
        if url not in kept:
            kept[url] = (now + ISOLATED_LINK_SECONDS, rules, self._resolve_link_now(url, flash_on_template_error))
        self.__isolated_links = kept
        return kept[url][2]

    def _resolve_link_now(self, url, flash_on_template_error=True):
        """Validate, Jinja2-render and de-'source:' a URL so it is safe to put in an href.

        Returns 'DISABLED' when the URL is missing/unsafe, or '' when its Jinja2 template
        could not be rendered.
        """
        # A URL without a template in it gives the same link every time, and whether it is a safe and valid one is
        # the slow part (several regular expressions and a URL parser): a list of 100,000 watches by name, or the
        # API's list, asked it for each of them on every request. Kept with the URL it is the answer for, so a
        # changed URL is looked at again. One with a template ({{ ... }}) is rendered anew every time, as before.
        url_rules = _url_rules()
        plain_link = self.__plain_link
        if plain_link is not None and plain_link[0] == url and plain_link[1] == url_rules:
            return plain_link[2]

        if not is_safe_valid_url(url):
            if isinstance(url, str) and url and not JINJA2_MARKER_PATTERN.search(url):
                self.__plain_link = (url, url_rules, 'DISABLED')
            return 'DISABLED'

        ready_url = url
        if JINJA2_MARKER_PATTERN.search(url):
            # Jinja2 available in URLs along with https://pypi.org/project/jinja2-time/
            try:
                ready_url = jinja_render(template_str=url)
            except Exception as e:
                logger.critical(f"Invalid URL template for: '{url}' - {str(e)}")
                # has_request_context() guard: this is also reached from worker threads and the
                # notification path, where flash() would raise "Working outside of request context".
                from flask import has_request_context
                if flash_on_template_error and has_request_context():
                    from flask import flash, url_for
                    from flask_babel import gettext
                    from markupsafe import Markup
                    # The URL is whatever was saved: % on the Markup escapes it, formatting the plain
                    # string first would put it in the page as markup
                    message = Markup(gettext('<a href="%(url)s">The URL %(watch_url)s is invalid and cannot be used, click to edit</a>')) % {
                        'url': url_for('ui.ui_edit.edit_page', uuid=self.get('uuid')) + '#general',
                        'watch_url': url,
                    }
                    flash(message, 'error')
                return ''

        if ready_url.startswith('source:'):
            ready_url=ready_url.replace('source:', '')

        # Also double check it after any Jinja2 formatting just incase
        if not is_safe_valid_url(ready_url):
            return 'DISABLED'
        if not JINJA2_MARKER_PATTERN.search(url):
            self.__plain_link = (url, url_rules, ready_url)
        return ready_url

    @property
    def link(self):
        """The URL that actually gets fetched/checked."""
        return self._resolve_link(self.get('url', ''))

    @property
    def open_link_override(self):
        """The resolved optional 'Link to Open', or '' when unset/unusable."""
        override = str(self.get('link_to_open') or '').strip()
        if not override:
            return ''

        # Don't flash on a broken template here - `link` already surfaces that for the watched URL,
        # and a bad "Link to Open" should never stop the page rendering.
        ready = self._resolve_link(override, flash_on_template_error=False)
        if not ready or ready == 'DISABLED':
            return ''
        return ready

    @property
    def open_link(self):
        """The URL a human should be sent to when they click through to "the site".

        Some watches point at an API endpoint or RSS feed that is useless in a browser -
        'Link to Open' lets the user store the real page for those. Falls back to `link`.
        """
        return self.open_link_override or self.link

    @property
    def domain_only_from_link(self):
        from urllib.parse import urlparse
        parsed = urlparse(self.link)
        domain = parsed.hostname
        return domain

    @property
    def processor_in_use(self):
        """What this watch is checked with: its own processor, or the one a group of it decides (see
        model/group_settings.py). self['processor'] is only what was chosen for the watch itself."""
        from changedetectionio.model.group_settings import DEFAULT_PROCESSOR, processor_group_choice
        choice = processor_group_choice(self, self._datastore)
        return choice.value if choice else self.get('processor') or DEFAULT_PROCESSOR

    def start_check_with_processor(self, processor):
        """Before each check. What the last check left behind belongs to the processor that made it: when it is another
        one now (a group decides it, or it was changed), 'previous_md5' is put away until that one is used again.
        Without this the first check after going back is a "change" that nobody made, and an unchanged page is
        skipped before the new processor has seen it."""
        last = self.get('last_checked_processor') or self.get('processor') or processor
        if last != processor:
            logger.info(f"Watch {self.get('uuid')} was checked with '{last}', now with '{processor}'")
            by_processor = dict(self.get('previous_md5_by_processor') or {})
            by_processor[last] = self.get('previous_md5')
            self['previous_md5'] = by_processor.pop(processor, False)
            self['previous_md5_by_processor'] = by_processor
            self['last_filter_config_hash'] = False
            if self.data_dir:
                Path(self.data_dir, 'last-checksum.txt').unlink(missing_ok=True)
        if self.get('last_checked_processor') != processor:
            self['last_checked_processor'] = processor

    @property
    def history_index_filename(self):
        # So that you dont try to view different histories in different 'diff' setups, can confuse cdio.
        processor = self.processor_in_use
        if not processor or processor == 'text_json_diff':
            return 'history.txt'

        # Every reader and writer joins this onto the watch's directory, so it must never hold a path.
        # Loading a watch already refuses such a name, this is for whatever sets it afterwards.
        if not is_plain_processor_name(processor):
            logger.error(f"{self.get('uuid')} - Processor name {processor!r} is not a plain name, using the default history index")
            return 'history.txt'

        return f'history-{processor}.txt'

    def clear_watch(self):
        import pathlib

        # Get list of processor config files to preserve
        from changedetectionio.processors import find_processors
        processor_names = [name for cls, name in find_processors()]
        processor_config_files = {f"{name}.json" for name in processor_names}
        # and the files plugins keep their settings for this watch in (watch_settings_files hook)
        from changedetectionio.pluggy_interface import collect_watch_settings_files
        processor_config_files |= collect_watch_settings_files(self)

        # JSON Data, Screenshots, Textfiles (history index and snapshots), HTML in the future etc
        # But preserve processor config files (they're configuration, not history data)
        # Use glob not rglob here for safety.
        for item in pathlib.Path(str(self.data_dir)).glob("*.*"):
            # Skip processor config files
            if item.name in processor_config_files:
                continue
            # A restored backup can bring a sub-directory with a dot in its name, unlink() raises on those
            if item.is_dir() and not item.is_symlink():
                continue
            # A save or check running now may rename its .tmp file away between glob() and here
            item.unlink(missing_ok=True)

        _forget_favicon_filename(self.data_dir)

        # Force the attr to recalculate
        bump = self.history

        # Do this last because it will trigger a recheck due to last_checked being zero
        self.update({
            'browser_steps_last_error_step': None,
            'check_count': 0,
            'fetch_time': 0.0,
            'has_ldjson_price_data': None,
            'last_checked': 0,
            'last_error': False,
            'last_notification_error': False,
            'last_viewed': 0,
            'previous_md5': False,
            'remote_server_reply': None,
            'track_ldjson_price_data': None
        })
        # The history of every processor is gone, so are their checksums
        self.pop('previous_md5_by_processor', None)

        watch_check_update = signal('watch_check_update')
        if watch_check_update:
            watch_check_update.send(watch_uuid=self.get('uuid'))

        return

    @property
    def is_source_type_url(self):
        return self.get('url', '').startswith('source:')

    @property
    def browser_config_store(self):
        """A read-only, file-backed view of browsers.json for THIS watch.

        The Watch only holds the raw settings data dict (self._datastore), not the full
        ChangeDetectionStore, so it can't reach the shared browser_config_store directly. The
        per-path registry hands back that same shared (mtime-cached) instance so the watch can
        self-resolve its browser config (id -> engine, group overrides) without threading the
        store through every call, and without re-reading browsers.json per watch per render.
        """
        from changedetectionio.model.browser_config import get_browser_config_store
        if not self._datastore_path:
            return None
        return get_browser_config_store(self._datastore_path)

    @property
    def _global_default_fetch_backend(self):
        """The global 'Default browser' (settings.application.fetch_backend) - the single source
        of truth that BOTH /settings/browsers (per-row radio) and Settings->Fetching write. May be a
        built-in engine name or a user browser-config id."""
        if self._datastore:
            return self._datastore['settings']['application'].get('fetch_backend', 'html_requests')
        return 'html_requests'

    @property
    def _fetch_route(self):
        """This watch's browser, or the one its groups / a plugin decide for it, and who decided. Same lookup as
        the check itself uses (pluggy_interface.resolve_fetch_route)."""
        # This object only holds the datastore's data, the lookup needs the datastore itself
        from changedetectionio import flask_app
        datastore = getattr(flask_app, 'datastore', None)
        if datastore is None:
            return {'fetch_backend': self.get('fetch_backend'), 'changed_by': {}}
        from changedetectionio.pluggy_interface import resolve_fetch_route
        return resolve_fetch_route(self, datastore)

    @property
    def fetch_backend_after_groups(self):
        """The browser for this watch after its groups / plugins, 'system' when none of them has one."""
        return self._fetch_route['fetch_backend'] or 'system'

    @property
    def fetch_route_changed_by(self):
        """Who decided the browser / proxy when it isn't the watch's own choice, see resolve_fetch_route()"""
        return self._fetch_route['changed_by']

    def _browser_supports_pdf(self, selected):
        """Can this browser hand back the original PDF bytes? A saved browser is judged by the engine it is
        built on."""
        from changedetectionio import content_fetchers
        store = self.browser_config_store
        engine = selected
        if store is not None:
            _entry, engine, _cfg = store.engine_and_config(selected)
        return bool(getattr(getattr(content_fetchers, engine or '', None), 'supports_pdf', False))

    @property
    def get_fetch_backend(self):
        """THE fully-resolved browser/engine selector this watch fetches with.

        Single source of truth for the whole app (content fetcher, watchlist status icon,
        capability checks, browser steps). Resolution order:

            1. a group that is used instead of the watch's own choice ('replace')
            2. the watch's own `fetch_backend`
            3. a group that is a fallback for a watch with none of its own
               (1-3: fetch_backend_after_groups, where a plugin has its say too)
            4. 'system' / unset -> the global Default browser (_global_default_fetch_backend)
            5. PDF watches      -> 'html_requests', but ONLY when the browser from 1-4 cannot hand
                                    back the original PDF bytes (FetcherCapabilities.supports_pdf) -
                                    a browser shows a PDF in its built-in viewer, so for the rest we
                                    fetch it and pdf2html the text instead

        Never returns 'system'. The value is a user browser-config id, a built-in engine name
        ('html_requests'/'html_webdriver'/...). Map it to the concrete
        engine with .resolved_fetch_engine; build the fetcher class/config via
        content_fetchers.resolve_content_fetcher (which consumes this).
        """
        selected = self.fetch_backend_after_groups
        if selected == 'system':
            selected = self._global_default_fetch_backend
        if self.is_pdf and not self._browser_supports_pdf(selected):
            return 'html_requests'
        return selected

    @property
    def resolved_fetch_engine(self):
        """The concrete engine name behind .get_fetch_backend - maps a browser-config id to its
        base_fetcher, or passes a built-in engine name straight through. Used for capability
        checks and the watchlist status icon so they agree with what actually fetches the page."""
        store = self.browser_config_store
        if store is None:
            engine = self.get_fetch_backend or 'html_requests'
        else:
            _entry, engine, _cfg = store.engine_and_config(self.get_fetch_backend)
            engine = engine or 'html_requests'
        # Same plugin override the fetch applies, so capability checks agree with what will fetch
        from changedetectionio.plugin_settings import apply_fetch_engine_override
        return apply_fetch_engine_override(self, engine)

    @property
    def fetcher_supports_screenshots(self):
        """True if the fetcher this watch resolves to supports screenshots. Honours group
        overrides + browser-config ids (via .resolved_fetch_engine). Works for built-in and
        plugin fetchers alike."""
        from changedetectionio import content_fetchers
        from changedetectionio.content_fetchers.base import FetcherCapabilities
        fetcher_class = getattr(content_fetchers, self.resolved_fetch_engine, None)
        return FetcherCapabilities.from_fetcher(fetcher_class).supports_screenshots

    @property
    def is_pdf(self):
        url = str(self.get("url") or "").lower()
        content_type = str(self.get("content-type") or "").lower()

        if content_type in ("none", "null", ""):
            content_type = ""

        return (
                url.endswith(".pdf")
                or content_type.split(";")[0].strip() == "application/pdf"
        )

    @property
    def label(self):
        # Used for sorting, display, etc
        return self.get('title') or self.get('page_title') or self.link

    @property
    def shows_page_title_in_list(self):
        """The page's <title> is shown for this watch in the watch list and the RSS feeds: the watch's own Yes or
        No, the system setting when the watch leaves it on "Default" (None)."""
        own = self.get('use_page_title_in_list')
        if own is not None:
            return bool(own)
        return bool(self._datastore['settings']['application'].get('ui', {}).get('use_page_title_in_list'))

    @property
    def list_label(self):
        """What the watch is called in the watch list and the RSS feeds. The watch's own title always wins, the
        page's <title> only counts when shows_page_title_in_list, the link is the last resort."""
        if self.shows_page_title_in_list:
            return self.label
        return self.get('title') or self.link

    @property
    def last_changed(self):
        self.__read_history_of_processor_in_use()
        # last_changed will be the newest snapshot, but when we have just one snapshot, it should be 0
        if self.__history_n <= 1:
            return 0
        if self.__newest_history_key:
            return int(self.__newest_history_key)
        return 0

    @property
    def history_n(self):
        self.__read_history_of_processor_in_use()
        return self.__history_n

    @property
    def history(self):
        """History index is just a text file as a list
            {watch-uuid}/history.txt

            contains a list like

            {epoch-time},{filename}\n

            We read in this list as the history information

        """
        tmp_history = {}

        # In the case we are only using the watch for processing without history
        if not self.data_dir:
            return []

        # Read the history file as a dict
        self.__history_index_read = self.history_index_filename
        fname = os.path.join(self.data_dir, self.__history_index_read)
        if os.path.isfile(fname):
            logger.debug(f"Reading watch history index for {self.get('uuid')}")

            # Entries restored from backup could contain absolute or traversal paths, never trust them.
            # basename() reduces every entry to a plain name, so the only remaining way out of data_dir
            # is a symlink. One directory listing replaces the per-line realpath() + exists() calls
            # (~10 syscalls per snapshot); only symlinks still pay for a realpath() containment check.
            # Note: scandir() never lists '.' or '..', so those are rejected as "not found".
            safe_data_dir = os.path.realpath(self.data_dir)
            with os.scandir(safe_data_dir) as it:
                dir_entries = {e.name: e for e in it}

            with open(fname, "r", encoding='utf-8') as f:
                for i in f.readlines():
                    if ',' in i:
                        k, v = i.strip().split(',', 1)

                        # The key ends up in snapshot filenames and in int(), and a restored backup can hold
                        # anything there. The app only ever writes a unix timestamp, take nothing else.
                        if not (k.isdigit() and k.isascii() and len(k) <= HISTORY_KEY_MAX_DIGITS):
                            k = k.strip()
                            if not (k.isdigit() and k.isascii() and len(k) <= HISTORY_KEY_MAX_DIGITS):
                                logger.warning(f"Skipping history entry of {self.get('uuid')}, its key is not a timestamp: {k[:80]!r}")
                                continue

                        snapshot_fname = os.path.basename(v.strip())
                        entry = dir_entries.get(snapshot_fname)
                        if entry is None:
                            continue

                        resolved_path = os.path.join(safe_data_dir, snapshot_fname)
                        if entry.is_symlink():
                            resolved_path = os.path.realpath(resolved_path)
                            if not resolved_path.startswith(safe_data_dir + os.sep):
                                logger.warning(f"Skipping unsafe history entry for {self.get('uuid')}: {v!r}")
                                continue
                            # Dangling symlink, same as the file not existing
                            if not os.path.exists(resolved_path):
                                continue

                        tmp_history[k] = resolved_path

        if len(tmp_history):
            self.__newest_history_key = list(tmp_history.keys())[-1]
        else:
            self.__newest_history_key = None

        self.__history_n = len(tmp_history)

        return tmp_history

    def __read_history_of_processor_in_use(self):
        """What is remembered of the history is of another index when a group changed the processor since"""
        if self.data_dir and self.__history_index_read != self.history_index_filename:
            bump = self.history

    @property
    def has_history(self):
        fname = os.path.join(self.data_dir, self.history_index_filename)
        return os.path.isfile(fname)

    @property
    def has_browser_steps(self):
        has_browser_steps = self.get('browser_steps') and list(filter(
            lambda s: (s['operation'] and len(s['operation']) and s['operation'] != 'Choose one' and s['operation'] != 'Goto site'),
            self.get('browser_steps')))

        return has_browser_steps

    @property
    def has_restock_info(self):
        # What the restock processor found stays on the watch when a group switches it back to text, that is not a "deal" anymore
        from changedetectionio.model.group_settings import DEFAULT_PROCESSOR
        if self.processor_in_use == DEFAULT_PROCESSOR:
            return False

        if self.get('restock') and self['restock'].get('in_stock') != None:
                return True

        return False

    # Returns the newest key, but if theres only 1 record, then it's counted as not being new, so return 0.
    @property
    def newest_history_key(self):
        self.__read_history_of_processor_in_use()
        if self.__newest_history_key is not None:
            return self.__newest_history_key

        if len(self.history) <= 1:
            return 0


        bump = self.history
        return self.__newest_history_key

    # Given an arbitrary timestamp, find the best history key for the [diff] button so it can preset a smarter from_version
    @property
    def get_from_version_based_on_last_viewed(self):

        """Unfortunately for now timestamp is stored as string key"""
        keys = list(self.history.keys())
        if not keys:
            return None
        if len(keys) == 1:
            return keys[0]

        last_viewed = int(self.get('last_viewed'))
        sorted_keys = sorted(keys, key=lambda x: int(x))
        sorted_keys.reverse()

        # When the 'last viewed' timestamp is greater than or equal the newest snapshot, return second newest
        if last_viewed >= int(sorted_keys[0]):
            return sorted_keys[1]
        
        # When the 'last viewed' timestamp is between snapshots, return the older snapshot
        for newer, older in list(zip(sorted_keys[0:], sorted_keys[1:])):
            if last_viewed < int(newer) and last_viewed >= int(older):
                return older

        # When the 'last viewed' timestamp is less than the oldest snapshot, return oldest
        return sorted_keys[-1]

    def safe_data_path(self, filename):
        """Path of `filename` directly in this watch's directory, None when it would be anywhere else.

        The name is often built from a snapshot timestamp, which can come from a request or a restored
        history index, so a path in it (or a symlink under that name) must not lead out of the directory.
        """
        filename = str(filename)
        if not filename or filename in ('.', '..') or '/' in filename or '\\' in filename or '\x00' in filename:
            logger.warning(f"Refusing filename with a path in it for watch {self.get('uuid')}: {filename[:80]!r}")
            return None

        base = os.path.realpath(self.data_dir)
        filepath = os.path.realpath(os.path.join(base, filename))
        if os.path.dirname(filepath) != base:
            logger.warning(f"Refusing path outside the watch directory for watch {self.get('uuid')}: {filename[:80]!r}")
            return None

        return filepath

    def snapshot_to_diff_from(self, contents):
        """The older one of two snapshots, as it is compared with the newer one (notifications, the difference page,
        API, RSS, AI summary..).

        For the Watch class of a processor whose snapshots are a report that ends with what changed: without taking
        that part out here, the changes of last time are in the difference as removed lines. Plugin API 0.10.0+.
        """
        return contents

    def get_history_snapshot(self, timestamp=None, filepath=None):
        """
        Accepts either timestamp or filepath
        :param timestamp:
        :param filepath:
        :return:
        """
        import brotli

        if not filepath:
            filepath = self.history[timestamp]

        # Confine every read to the watch's own data directory — defence in depth
        # against any path that bypasses the history parser (e.g. direct filepath= callers).
        # Set HISTORY_SNAPSHOT_FILE_ALLOW_OUTSIDE_WATCH_DATADIR=true to disable (not recommended).
        if self.data_dir and not strtobool(os.getenv('HISTORY_SNAPSHOT_FILE_ALLOW_OUTSIDE_WATCH_DATADIR', 'False')):
            safe_data_dir = os.path.realpath(self.data_dir)
            resolved = os.path.realpath(filepath)
            if not (resolved.startswith(safe_data_dir + os.sep) or resolved == safe_data_dir):
                raise PermissionError(f"Snapshot path {filepath!r} is outside the watch data directory")

        # Check if binary file (image, PDF, etc.)
        # Binary files are NEVER saved with .br compression, only text files are
        binary_extensions = ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.pdf', '.bin', '.jfif')
        is_binary = any(filepath.endswith(ext) for ext in binary_extensions)

        # Only look for .br versions for text files
        if not is_binary:
            # See if a brotli version exists and switch to that (text files only)
            if not filepath.endswith('.br') and os.path.isfile(f"{filepath}.br"):
                filepath = f"{filepath}.br"

            # OR in the backup case that the .br does not exist, but the plain one does
            if filepath.endswith('.br') and not os.path.isfile(filepath):
                if os.path.isfile(filepath.replace('.br', '')):
                    filepath = filepath.replace('.br', '')

        # Handle .br compressed text files
        if filepath.endswith('.br'):
            # Brotli doesnt have a fileheader to detect it, so we rely on filename
            # https://www.rfc-editor.org/rfc/rfc7932
            # Note: .br should ONLY exist for text files, never binary
            with open(filepath, 'rb') as f:
                return brotli.decompress(f.read()).decode('utf-8')

        # Binary file - return raw bytes
        if is_binary:
            with open(filepath, 'rb') as f:
                return f.read()

        # Text file - decode to string
        with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
            return f.read()

    def _write_atomic(self, dest, data, mode='wb'):
        """Write data atomically to dest using a temp file"""
        import tempfile
        with tempfile.NamedTemporaryFile(mode, delete=False, dir=self.data_dir) as tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp_path = tmp.name
        os.replace(tmp_path, dest)

    def history_trim(self, newest_n_items):
        from pathlib import Path
        # Sort by timestamp (key)
        sorted_items = sorted(self.history.items(), key=lambda x: int(x[0]))

        keep_part = dict(sorted_items[-newest_n_items:])
        delete_part = dict(sorted_items[:-newest_n_items])
        logger.info( f"[{self.get('uuid')}] Trimming history to most recent {newest_n_items} items, keeping {len(keep_part)} items deleting {len(delete_part)} items.")

        if delete_part:
            # A snapshot is named after the checksum of its text, a page that went back to earlier text
            # shares its file with the older item
            still_used = set(keep_part.values())
            for item in delete_part.items():
                if item[1] in still_used:
                    continue
                try:
                    Path(item[1]).unlink(missing_ok=True)
                except Exception as e:
                    logger.critical(f"{str(e)}")
                finally:
                    logger.debug(f"[{self.get('uuid')}] Deleted {item[1]} history snapshot")
        try:
            dest = os.path.join(self.data_dir, self.history_index_filename)
            output = "\r\n".join(
                f"{k},{Path(v).name}"
                for k, v in keep_part.items()
            )+"\r\n"
            self._write_atomic(dest=dest, data=output, mode='w')
        except Exception as e:
            logger.critical(f"{str(e)}")
        finally:
            logger.debug(f"[{self.get('uuid')}] Updated history index {dest}")

        # reimport
        bump = self.history
        gc_debounce.collect('watch.history_bump')

    # Save some text file to the appropriate path and bump the history
    # result_obj from fetch_site_status.run()
    def save_history_blob(self, contents, timestamp, snapshot_id=None):
        """
        The file is named after the checksum of what is saved in it, so the same text is stored only once.
        Not after 'previous_md5', that is without the ignored text, different texts can have the same one.

        snapshot_id is not used anymore, it is still accepted because plugins can pass it.
        """
        self.__read_history_of_processor_in_use()
        logger.trace(f"{self.get('uuid')} - Updating {self.history_index_filename} with timestamp {timestamp}")

        self.ensure_data_dir_exists()
        skip_brotli = strtobool(os.getenv('DISABLE_BROTLI_TEXT_SNAPSHOT', 'False'))

        data = contents if isinstance(contents, bytes) else contents.encode('utf-8')
        # sha256 and not md5, an existing file with an md5 name can hold another text than its name says
        checksum = hashlib.sha256(data).hexdigest()

        # Binary data - detect file type and save without compression
        if isinstance(contents, bytes):
            try:
                import puremagic
                detections = puremagic.magic_string(contents[:2048])
                ext = detections[0].extension if detections else 'bin'
                # Strip leading dot if present (puremagic returns extensions like '.jfif')
                ext = ext.lstrip('.')
                if detections:
                    logger.trace(f"Detected file type: {detections[0].mime_type} -> extension: {ext}")
            except Exception as e:
                logger.warning(f"puremagic detection failed: {e}, using 'bin' extension")
                ext = 'bin'

            snapshot_fname = f"{checksum}.{ext}"
            dest = os.path.join(self.data_dir, snapshot_fname)
            self._write_atomic(dest, data)
            logger.trace(f"Saved binary snapshot as {snapshot_fname} ({len(contents)} bytes)")

        # Text data - use brotli compression if enabled and above threshold
        else:
            if not skip_brotli and len(contents) > BROTLI_COMPRESS_SIZE_THRESHOLD:
                # Compressed text
                import brotli
                snapshot_fname = f"{checksum}.txt.br"
                dest = os.path.join(self.data_dir, snapshot_fname)

                if not os.path.exists(dest):
                    try:
                        actual_dest = _brotli_save(data, dest, mode=brotli.MODE_TEXT, fallback_uncompressed=True)
                        if actual_dest != dest:
                            snapshot_fname = os.path.basename(actual_dest)
                    except Exception as e:
                        logger.error(f"{self.get('uuid')} - Brotli compression failed: {e}")
                        # Fallback to uncompressed
                        snapshot_fname = f"{checksum}.txt"
                        dest = os.path.join(self.data_dir, snapshot_fname)
                        self._write_atomic(dest, data)
            else:
                # Plain text
                snapshot_fname = f"{checksum}.txt"
                dest = os.path.join(self.data_dir, snapshot_fname)
                self._write_atomic(dest, data)

        # Append to history.txt atomically
        index_fname = os.path.join(self.data_dir, self.history_index_filename)
        index_line = f"{timestamp},{snapshot_fname}\n"

        with open(index_fname, 'a', encoding='utf-8') as f:
            f.write(index_line)
            f.flush()
            os.fsync(f.fileno())

        # Update internal state
        self.__newest_history_key = timestamp
        self.__history_n += 1

        # MANUAL CHAIN RESOLUTION: Watch → Global
        # With Pydantic, this would become: maxlen = watch.resolved_history_snapshot_max_length
        # @computed_field def resolved_history_snapshot_max_length(self) -> Optional[int]:
        #     if self.history_snapshot_max_length: return self.history_snapshot_max_length
        #     if tag := self._get_override_tag(): return tag.history_snapshot_max_length
        #     return self._datastore.settings.history_snapshot_max_length
        maxlen = self.get('history_snapshot_max_length') or self.get_global_setting('application', 'history_snapshot_max_length')

        if maxlen and self.__history_n and self.__history_n > maxlen:
            self.history_trim(newest_n_items=maxlen)

        # @todo bump static cache of the last timestamp so we dont need to examine the file to set a proper ''viewed'' status
        return snapshot_fname

    @property
    def has_empty_checktime(self):
        # using all() + dictionary comprehension
        # Check if all values are 0 in dictionary
        res = all(x == None or x == False or x==0 for x in (self.get('time_between_check') or {}).values())
        return res

    def ensure_valid_time_between_check(self):
        """
        "Don't use the default" with no interval of its own leaves no threshold at all, so force it back to
        the system default. Returns True if the watch was changed.
        """
        if not validate_time_between_check_required(self):
            return False

        logger.warning(f"Watch '{self.get('url')}' - {self.get('uuid')} - 'time_between_check' has no interval set but "
                       f"'time_between_check_use_default' is False, forcing 'time_between_check_use_default' "
                       f"to True so the system default recheck time is used.")
        self['time_between_check_use_default'] = True
        return True

    def threshold_seconds(self):
        return time_between_check_to_seconds(self.get('time_between_check'))

    # Iterate over all history texts and see if something new exists
    # Always applying .strip() to start/end but optionally replace any other whitespace
    def lines_contain_something_unique_compared_to_history(self, lines: list, ignore_whitespace=False):
        local_lines = set([])
        if lines:
            if ignore_whitespace:
                if isinstance(lines[0], str): # Can be either str or bytes depending on what was on the disk
                    local_lines = set([l.translate(TRANSLATE_WHITESPACE_TABLE).lower() for l in lines])
                else:
                    local_lines = set([l.decode('utf-8').translate(TRANSLATE_WHITESPACE_TABLE).lower() for l in lines])
            else:
                if isinstance(lines[0], str): # Can be either str or bytes depending on what was on the disk
                    local_lines = set([l.strip().lower() for l in lines])
                else:
                    local_lines = set([l.decode('utf-8').strip().lower() for l in lines])


        # Compare each lines (set) against each history text file (set) looking for something new..
        existing_history = set({})
        for k, v in self.history.items():
            content = self.get_history_snapshot(filepath=v)

            if ignore_whitespace:
                alist = set([line.translate(TRANSLATE_WHITESPACE_TABLE).lower() for line in content.splitlines()])
            else:
                alist = set([line.strip().lower() for line in content.splitlines()])

            existing_history = existing_history.union(alist)

        # Check that everything in local_lines(new stuff) already exists in existing_history - it should
        # if not, something new happened
        return not local_lines.issubset(existing_history)

    def get_screenshot(self):
        fname = os.path.join(self.data_dir, "last-screenshot.png")
        if os.path.isfile(fname):
            return fname

        # False is not an option for AppRise, must be type None
        return None

    def favicon_is_expired(self):
        favicon_fname = self.get_favicon_filename()
        import glob
        import time

        if not favicon_fname:
            return True
        try:
            # Newest by mtime rather than whatever the directory happens to list first.
            # Older versions of bump_favicon() left any previous save under a different
            # extension in place, so a watch whose icon changed type can have more than one
            # favicon.* file. glob order is os.scandir order - stable, but decided by
            # filename hash - so for some extension pairs the stale file wins every single
            # time, the age check always fails, and the favicon is refetched on every check
            # forever. Measured: 3 of 10 realistic extension pairs lose that way.
            candidates = glob.glob(os.path.join(self.data_dir, "favicon.*"))
            if not candidates:
                # get_favicon_filename() is served from a module-level cache, so it can say
                # yes after the file has been removed. Not an error, just a refetch.
                logger.trace(f"No favicon file in {self.data_dir}, treating as expired")
                return True
            fname = max(candidates, key=os.path.getmtime)
            logger.trace(f"Favicon file found at {fname}")
            file_age = int(time.time() - os.path.getmtime(fname))
            logger.trace(f"Favicon file age is {file_age}s")
            if file_age < FAVICON_RESAVE_THRESHOLD_SECONDS:
                return False
        except Exception as e:
            # Deliberately broad: this runs inline on the check path (it is an argument to
            # fetcher.run()), so it must never be the reason a watch fails. Not critical
            # either - the only cost of getting it wrong is one extra favicon fetch.
            logger.warning(f"Could not check favicon age in {self.data_dir}, will refetch: {e}")
            return True

        # Also in the case that the file didnt exist
        return True

    def bump_favicon(self, url, favicon_base_64: str, mime_type: str = None) -> None:
        from urllib.parse import urlparse
        import base64
        import binascii
        import re

        MAX_FAVICON_BYTES = 1 * 1024 * 1024  # 1 MB

        MIME_TO_EXT = {
            'image/png': 'png',
            'image/x-icon': 'ico',
            'image/vnd.microsoft.icon': 'ico',
            'image/jpeg': 'jpg',
            'image/gif': 'gif',
            'image/svg+xml': 'svg',
            'image/webp': 'webp',
            'image/bmp': 'bmp',
        }

        extension = None

        # If the caller already resolved the MIME type (e.g. from blob.type or a data URI),
        # use that directly — it's more reliable than guessing from a URL path.
        if mime_type:
            extension = MIME_TO_EXT.get(mime_type.lower().split(';')[0].strip(), None)

        # Fall back to extracting extension from URL path, unless it's a data URI.
        if not extension and url and not url.startswith('data:'):
            try:
                parsed = urlparse(url)
                filename = os.path.basename(parsed.path)
                (_base, ext) = filename.lower().strip().rsplit('.', 1)
                extension = ext
            except ValueError:
                logger.warning(f"UUID: {self.get('uuid')} Cant work out file extension from '{url}', defaulting to ico")

        # Handle data URIs: extract MIME type from the URI itself when not already known
        if not extension and url and url.startswith('data:'):
            m = re.match(r'^data:([^;]+);base64,', url)
            if m:
                extension = MIME_TO_EXT.get(m.group(1).lower(), None)

        if not extension:
            extension = 'ico'

        fname = os.path.join(self.data_dir, f"favicon.{extension}")

        try:
            # validate=True makes sure the string only contains valid base64 chars
            decoded = base64.b64decode(favicon_base_64, validate=True)
        except (binascii.Error, ValueError) as e:
            logger.warning(f"UUID: {self.get('uuid')} FavIcon save data (Base64) corrupt? {str(e)}")
            return None

        if len(decoded) > MAX_FAVICON_BYTES:
            logger.warning(f"UUID: {self.get('uuid')} Favicon too large ({len(decoded)} bytes), skipping")
            return None

        try:
            with open(fname, 'wb') as f:
                f.write(decoded)

            # Drop any previous save under a different extension, or the watch ends up
            # holding several favicon.* files and favicon_is_expired() has to guess which one
            # describes the current icon. Only after the write, so a failed write keeps the old icon.
            import glob
            for stale in glob.glob(os.path.join(self.data_dir, "favicon.*")):
                if os.path.abspath(stale) == os.path.abspath(fname):
                    continue
                try:
                    os.unlink(stale)
                    logger.debug(f"UUID: {self.get('uuid')} removed superseded favicon {stale}")
                except OSError as e:
                    logger.debug(f"UUID: {self.get('uuid')} could not remove {stale}: {e}")

            # Invalidate module-level favicon filename cache for this watch
            _forget_favicon_filename(self.data_dir)

            # A signal that could trigger the socket server to update the browser also
            watch_check_update = signal('watch_favicon_bump')
            if watch_check_update:
                watch_check_update.send(watch_uuid=self.get('uuid'))

        except Exception as e:
            logger.warning(f"UUID: {self.get('uuid')} error saving FavIcon to {fname} - {str(e)}")
            return None

        # @todo - Store some checksum and only write when its different
        logger.debug(f"UUID: {self.get('uuid')} updated favicon to at {fname}")

    def clear_favicon(self) -> None:
        """Remove any saved favicon.* so favicon_is_expired() reports it missing and it gets refetched."""
        import glob
        if not self.data_dir:
            return
        for fname in glob.glob(os.path.join(self.data_dir, "favicon.*")):
            try:
                os.unlink(fname)
            except OSError as e:
                logger.warning(f"UUID: {self.get('uuid')} could not remove favicon {fname}: {e}")
        _forget_favicon_filename(self.data_dir)

    def get_favicon_filename(self) -> str | None:
        """
        Find any favicon.* file in the watch data directory.

        Uses a module-level cache keyed by data_dir to survive Watch object recreation,
        deepcopy (which drops instance attrs), and concurrent request races.
        Invalidated when a favicon is saved or cleared, or the watch history is cleared.

        Returns:
            str: Basename of the favicon file, or None if not found.
        """
        cached = _FAVICON_FILENAME_CACHE.get(self.data_dir, _MISSING)
        if cached is not _MISSING:
            return cached

        import glob
        with _FAVICON_FILENAME_LOCK:
            files = glob.glob(os.path.join(self.data_dir, "favicon.*"))
            fname = os.path.basename(files[0]) if files else None
            _FAVICON_FILENAME_CACHE[self.data_dir] = fname
        return fname

    def get_screenshot_as_thumbnail(self, max_age=3200):
        """Return path to a square thumbnail of the most recent screenshot.

        Creates a 150x150 pixel thumbnail from the top portion of the screenshot.

        Args:
            max_age: Maximum age in seconds before recreating thumbnail

        Returns:
            Path to thumbnail or None if no screenshot exists
        """
        import os
        import time

        thumbnail_path = os.path.join(self.data_dir, "thumbnail.jpeg")
        top_trim = 500  # Pixels from top of screenshot to use

        screenshot_path = self.get_screenshot()
        if not screenshot_path:
            return None

        # Reuse thumbnail if it's fresh and screenshot hasn't changed
        if os.path.isfile(thumbnail_path):
            thumbnail_mtime = os.path.getmtime(thumbnail_path)
            screenshot_mtime = os.path.getmtime(screenshot_path)

            if screenshot_mtime <= thumbnail_mtime and time.time() - thumbnail_mtime < max_age:
                return thumbnail_path

        try:
            from PIL import Image

            with Image.open(screenshot_path) as img:
                # Crop top portion first (full width, top_trim height)
                top_crop_height = min(top_trim, img.height)
                img = img.crop((0, 0, img.width, top_crop_height))

                # Create a smaller intermediate image (to reduce memory usage)
                aspect = img.width / img.height
                interim_width = min(top_trim, img.width)
                interim_height = int(interim_width / aspect) if aspect > 0 else top_trim
                img = img.resize((interim_width, interim_height), Image.NEAREST)

                # Convert to RGB if needed
                if img.mode != 'RGB':
                    img = img.convert('RGB')

                # Crop to square from top center
                square_size = min(img.width, img.height)
                left = (img.width - square_size) // 2
                img = img.crop((left, 0, left + square_size, square_size))

                # Final resize to exact thumbnail size with better filter
                img = img.resize((350, 350), Image.BILINEAR)

                # Save with optimized settings
                img.save(thumbnail_path, "JPEG", quality=75, optimize=True)

            return thumbnail_path

        except Exception as e:
            logger.error(f"Error creating thumbnail for {self.get('uuid')}: {str(e)}")
            return None

    def get_screenshot_part(self, which='latest', offset=0, max_width=1024, max_height=1568, quality=70):
        """A readable slice of a screenshot, as JPEG bytes, for an AI model or anything else that can't take a
        20000 pixel tall full-page capture: scaled to at most max_width wide, then max_height of it from `offset`
        (in pixels of the scaled image) down. Page through a long capture by raising offset.

        :param which: 'latest' (last-screenshot.png) or 'error' (the one taken when the last check failed)
        :return: (jpeg_bytes, info) or (None, None) without that screenshot. info: {'width', 'height' (the scaled
                 full capture), 'offset', 'part_height', 'taken' (unix seconds)}
        """
        path = self.get_screenshot() if which == 'latest' else self.get_error_snapshot()
        if not path:
            return None, None
        from io import BytesIO
        from PIL import Image
        with Image.open(path) as img:
            img = img.convert('RGB')
            if img.width > max_width:
                img = img.resize((max_width, max(1, round(img.height * max_width / img.width))), Image.BILINEAR)
            offset = max(0, min(int(offset or 0), max(0, img.height - 1)))
            part = img.crop((0, offset, img.width, min(img.height, offset + max_height)))
            out = BytesIO()
            part.save(out, 'JPEG', quality=quality, optimize=True)
            return out.getvalue(), {'width': img.width, 'height': img.height, 'offset': offset,
                                    'part_height': part.height, 'taken': int(os.path.getmtime(path))}

    def __get_file_ctime(self, filename):
        fname = os.path.join(self.data_dir, filename)
        if os.path.isfile(fname):
            return int(os.path.getmtime(fname))
        return False

    @property
    def error_text_ctime(self):
        return self.__get_file_ctime('last-error.txt')

    @property
    def snapshot_text_ctime(self):
        if self.history_n==0:
            return False

        timestamp = list(self.history.keys())[-1]
        return int(timestamp)

    @property
    def snapshot_screenshot_ctime(self):
        return self.__get_file_ctime('last-screenshot.png')

    @property
    def snapshot_error_screenshot_ctime(self):
        return self.__get_file_ctime('last-error-screenshot.png')

    def get_error_text(self):
        """Return the text saved from a previous request that resulted in a non-200 error"""
        fname = os.path.join(self.data_dir, "last-error.txt")
        if os.path.isfile(fname):
            with open(fname, 'r', encoding='utf-8') as f:
                return f.read()
        return False

    def get_error_snapshot(self):
        """Return path to the screenshot that resulted in a non-200 error"""
        fname = os.path.join(self.data_dir, "last-error-screenshot.png")
        if os.path.isfile(fname):
            return fname
        return False


    @staticmethod
    def _llm_summary_prompt_hash(prompt: str) -> str:
        """8-char hex hash of the prompt — used to detect when the prompt changes."""
        import hashlib
        return hashlib.md5(prompt.encode('utf-8', errors='replace')).hexdigest()[:8]

    def get_llm_diff_summary(self, from_version, to_version, prompt: str = '') -> str:
        """Return the cached AI Change Summary for this from→to + prompt combination, or ''.

        The prompt hash is embedded in the filename so that a changed prompt
        automatically produces a cache miss and triggers regeneration.
        """
        prompt_hash = self._llm_summary_prompt_hash(prompt)
        # The versions come from request arguments
        fname = self.safe_data_path(f'change-summary-{from_version}-to-{to_version}-{prompt_hash}.txt')
        if not fname or not os.path.isfile(fname):
            logger.debug(f"LLM cached diff summary '{fname}' NOT found")
            return ''
        with open(fname, 'r', encoding='utf-8') as f:
            logger.debug(f"LLM cached diff summary '{fname}' FOUND")
            return f.read().strip()

    def save_llm_diff_summary(self, summary: str, from_version, to_version, prompt: str = ''):
        """Persist the AI Change Summary keyed by version pair + prompt hash."""
        self.ensure_data_dir_exists()
        prompt_hash = self._llm_summary_prompt_hash(prompt)
        fname = self.safe_data_path(f'change-summary-{from_version}-to-{to_version}-{prompt_hash}.txt')
        if not fname:
            return
        tmp = fname + '.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                f.write(summary)
            os.replace(tmp, fname)
        except OSError as e:
            logger.warning(f"Could not write LLM summary cache {fname}: {e}")

    def pause(self):
        self['paused'] = True

    def unpause(self):
        self['paused'] = False

    def toggle_pause(self):
        self['paused'] ^= True

    def toggle_pin(self):
        # 'pinned' is not one of the keys every watch has (model/__init__.py): only a pinned watch carries
        # it, so the many that are not pinned cost nothing in memory or in their watch.json
        if self.get('pinned'):
            self.pop('pinned', None)
        else:
            self['pinned'] = True

    @property
    def is_pinned(self):
        """Kept at the top of the watch list, whatever the list is sorted by: pinned by hand, or not checked
        yet while Settings > UI "Pin new items until they are checked the first time" is on (so one that was
        just added is not lost in a long list)."""
        if self.get('pinned'):
            return True
        if not self.get('last_checked'):
            return bool(self._datastore['settings']['application'].get('ui', {}).get('pin_new_until_checked'))
        return False

    def mute(self):
        self['notification_muted'] = True

    def unmute(self):
        self['notification_muted'] = False

    def toggle_mute(self):
        self['notification_muted'] ^= True

    def _get_commit_data(self):
        """
        Prepare watch data for commit.

        Excludes processor_config_* keys (stored in separate files).
        Excludes __-prefixed keys (transient in-memory state — must not persist to disk).
        Normalizes browser_steps to empty list if no meaningful steps.
        """
        import copy

        snapshot = dict(self)

        # Exclude processor config keys (stored separately) and __-prefixed transient keys
        watch_dict = {
            k: copy.deepcopy(v) for k, v in snapshot.items()
            if not k.startswith('processor_config_') and not k.startswith('__')
        }

        # Normalize browser_steps: if no meaningful steps, save as empty list
        if not self.has_browser_steps:
            watch_dict['browser_steps'] = []

        return watch_dict

    # _save_to_disk() method provided by EntityPersistenceMixin
    # commit() method inherited from watch_base


    def extra_notification_token_values(self):
        # Used for providing extra tokens
        # return {'widget': 555}
        return {}

    def extra_notification_token_placeholder_info(self):
        # Used for providing extra tokens
        # return [('widget', "Get widget amounts")]
        return []


    def extract_regex_from_all_history(self, regex):
        """Run the regex over every text snapshot, the matches go to a CSV in the watch's data dir.

        :return: the CSV filename, or False when nothing matched
        :raises ValueError: the regex is invalid or longer than FIND_CHANGE_MAX_PATTERN
        :raises TimeoutError: the regex took longer than REGEX_TIMEOUT_SECONDS on one snapshot (catastrophic
            backtracking), the rest of the history is not scanned
        """
        import csv
        import datetime
        # The 'regex' package enforces the timeout inside the matcher, so it works in any thread
        import regex as regex_lib
        from changedetectionio.jinja2_custom.plugins import regex as regex_plugin

        if len(regex) > self.FIND_CHANGE_MAX_PATTERN:
            raise ValueError(f"The regex is too long, at most {self.FIND_CHANGE_MAX_PATTERN} characters")
        try:
            compiled = regex_lib.compile(regex, regex_lib.MULTILINE)
        except regex_lib.error as e:
            raise ValueError(f"Invalid regex: {e}")
        timeout = regex_plugin.REGEX_TIMEOUT_SECONDS

        csv_output_filename = False
        csv_writer = False
        f = None

        try:
            # self.history will be keyed with the full path
            for k, fname in self.history.items():
                if os.path.isfile(fname):
                    contents = self.get_history_snapshot(timestamp=k)
                    res = compiled.findall(contents, timeout=timeout)
                    if res:
                        if not csv_writer:
                            # A file on the disk can be transferred much faster via flask than a string reply
                            csv_output_filename = f"report-{self.get('uuid')}.csv"
                            f = open(os.path.join(self.data_dir, csv_output_filename), 'w')
                            csv_writer = csv.writer(f, delimiter=',', quotechar='"', quoting=csv.QUOTE_MINIMAL)
                            csv_writer.writerow(['Epoch seconds', 'Date'])

                        date_str = datetime.datetime.fromtimestamp(int(k)).strftime('%Y-%m-%d %H:%M:%S')
                        for r in res:
                            row = [k, date_str]
                            if isinstance(r, str):
                                row.append(r)
                            else:
                                row += r
                            csv_writer.writerow(row)
        finally:
            if f:
                f.close()

        return csv_output_filename


    # A find_change()/line_timeline() regex longer than this is refused, same limit as the regex_replace Jinja2 filter
    FIND_CHANGE_MAX_PATTERN = 500
    # Lines are cut at this before they're compared and returned
    FIND_CHANGE_MAX_LINE = 300
    # line_timeline() stops collecting (and says it's incomplete) past this many distinct lines
    LINE_TIMELINE_MAX_LINES = 100_000

    def _line_matcher(self, text, regex=False, case_sensitive=False):
        """A function(line) -> bool for plain text (substring) or a regex.

        :raises ValueError: no text, or the regex is invalid or too long
        The regex matcher raises TimeoutError when one line takes longer than REGEX_TIMEOUT_SECONDS (catastrophic
        backtracking), the same ReDoS protection as the regex_replace Jinja2 filter. It's left to propagate so the
        caller can say so instead of reporting "not found".
        """
        text = str(text or '')
        if not text.strip():
            raise ValueError("Give some text to look for")
        if regex:
            if len(text) > self.FIND_CHANGE_MAX_PATTERN:
                raise ValueError(f"The regex is too long, at most {self.FIND_CHANGE_MAX_PATTERN} characters")
            # The 'regex' package enforces the timeout inside the matcher, so it works in any thread
            import regex as regex_lib
            from changedetectionio.jinja2_custom.plugins import regex as regex_plugin
            try:
                compiled = regex_lib.compile(text, 0 if case_sensitive else regex_lib.IGNORECASE)
            except regex_lib.error as e:
                raise ValueError(f"Invalid regex: {e}")
            timeout = regex_plugin.REGEX_TIMEOUT_SECONDS
            return lambda line: compiled.search(line, timeout=timeout) is not None
        if case_sensitive:
            return lambda line: text in line
        needle = text.casefold()
        return lambda line: needle in line.casefold()

    def _history_texts(self, from_ts=None, to_ts=None, deadline=None, state=None):
        """(timestamp, text) of each snapshot in the range, oldest first, reading the history index once
        (get_history_snapshot(timestamp=...) re-reads it on every call).

        Fills `state` with snapshots_total, snapshots_searched and incomplete (stopped at `deadline`, a
        time.monotonic() value). Binary history (image/PDF processors) gives '' as there's no text to search.
        """
        import time
        state = state if state is not None else {}
        history = self.history or {}
        keys = sorted(history.keys(), key=int)
        state.update({'snapshots_total': len(keys), 'snapshots_searched': 0, 'incomplete': False})
        for k in keys:
            ts = int(k)
            if (from_ts is not None and ts < from_ts) or (to_ts is not None and ts > to_ts):
                continue
            if deadline and time.monotonic() > deadline:
                state['incomplete'] = True
                return
            # Lets other requests/greenlets run between snapshots, this runs inside a web request
            time.sleep(0)
            content = self.get_history_snapshot(filepath=history[k])
            state['snapshots_searched'] += 1
            yield ts, content if isinstance(content, str) else ''

    def find_change(self, text, regex=False, case_sensitive=False, from_ts=None, to_ts=None, deadline=None):
        """When `text` was on the page, searched line by line in one pass over the history.

        Answers "when did the price become 319?" or "when did 'Out of stock' go away?" without fetching snapshots
        one by one to narrow it down. Snapshots are only saved when the page changed, so first_seen is when it was
        first detected.

        :param text: plain text to look for, or a regular expression when regex=True (matched against each line)
        :param from_ts/to_ts: only search snapshots inside this range of unix seconds (both included)
        :param deadline: a time.monotonic() value, stop there and return what was found with 'incomplete': True
        :return: {'periods': [{'first_seen', 'last_seen', 'gone_at', 'snapshots', 'line'}],
                  'lines': [{'line', 'first_seen', 'last_seen', 'snapshots'}],
                  'snapshots_searched', 'snapshots_total', 'matching_snapshots', 'incomplete'}
                 periods: runs of consecutive snapshots with a match (a text can come and go), gone_at is the first
                 later snapshot without one, None when there was still one at the last snapshot searched, line is
                 the first matching line of the period's first snapshot.
                 lines: every distinct matching line, by when it first appeared, e.g. every headline that mentions
                 a word, not only the first one of each period.
        :raises ValueError: no text, or the regex is invalid or too long
        :raises TimeoutError: the regex took longer than REGEX_TIMEOUT_SECONDS on one line
        """
        matches = self._line_matcher(text, regex, case_sensitive)
        state, periods, current, matching, lines = {}, [], None, 0, {}
        for ts, content in self._history_texts(from_ts, to_ts, deadline, state):
            found = [line[:self.FIND_CHANGE_MAX_LINE] for line in (raw.strip() for raw in content.splitlines())
                     if line and matches(line)]
            if not found:
                if current is not None:
                    current['gone_at'] = ts
                    current = None
                continue
            matching += 1
            if current is None:
                current = {'first_seen': ts, 'last_seen': ts, 'gone_at': None, 'snapshots': 0, 'line': found[0]}
                periods.append(current)
            current['last_seen'] = ts
            current['snapshots'] += 1
            for line in dict.fromkeys(found):
                entry = lines.setdefault(line, {'line': line, 'first_seen': ts, 'last_seen': ts, 'snapshots': 0})
                entry['last_seen'] = ts
                entry['snapshots'] += 1
        return {'periods': periods, 'lines': list(lines.values()), 'matching_snapshots': matching, **state}

    def line_timeline(self, from_ts=None, to_ts=None, deadline=None, text=None, regex=False, case_sensitive=False,
                      min_length=2):
        """Every line that was ever on the page, with when it first and last appeared.

        For lists that grow and shrink (tour dates, a festival line-up, headlines, a changelog) this is the answer
        to "what was added, and when?" in one pass, where diffs would repeat the same lines over and over. A line
        that disappears and comes back (a page flipping between two layouts) is not new again: it keeps its first
        first_seen.

        :param text: optional, only lines containing this (or matching it with regex=True)
        :param min_length: lines shorter than this are skipped (stray punctuation, list bullets)
        :return: {'lines': [{'line', 'first_seen', 'last_seen', 'snapshots', 'at_start', 'still_there'}],
                  'first_snapshot', 'last_snapshot', 'snapshots_searched', 'snapshots_total', 'incomplete'}
                 lines are oldest first (page order within a snapshot); at_start: already on the first snapshot
                 searched, so first_seen isn't when it was added; still_there: on the last snapshot searched.
        :raises ValueError/TimeoutError: as find_change(), for `text`
        """
        matches = self._line_matcher(text, regex, case_sensitive) if str(text or '').strip() else None
        state, lines, first_ts, last_ts = {}, {}, None, None
        for ts, content in self._history_texts(from_ts, to_ts, deadline, state):
            first_ts = ts if first_ts is None else first_ts
            last_ts = ts
            for line in dict.fromkeys(raw.strip()[:self.FIND_CHANGE_MAX_LINE] for raw in content.splitlines()):
                if len(line) < min_length or (matches and not matches(line)):
                    continue
                entry = lines.get(line)
                if entry is None:
                    if len(lines) >= self.LINE_TIMELINE_MAX_LINES:
                        state['incomplete'] = True
                        continue
                    lines[line] = {'line': line, 'first_seen': ts, 'last_seen': ts, 'snapshots': 1}
                else:
                    entry['last_seen'] = ts
                    entry['snapshots'] += 1
        for entry in lines.values():
            entry['at_start'] = entry['first_seen'] == first_ts
            entry['still_there'] = entry['last_seen'] == last_ts
        # sorted() is stable, so lines first seen in the same snapshot keep their page order
        return {'lines': sorted(lines.values(), key=lambda e: e['first_seen']), 'first_snapshot': first_ts,
                'last_snapshot': last_ts, **state}

    def has_special_diff_filter_options_set(self):

        # All False - nothing would be done, so act like it's not processable
        if not self.get('filter_text_added', True) and not self.get('filter_text_replaced', True) and not self.get('filter_text_removed', True):
            return False

        # Or one is set
        if not self.get('filter_text_added', True) or not self.get('filter_text_replaced', True) or not self.get('filter_text_removed', True):
            return True

        # None is set
        return False

    def save_error_text(self, contents):
        self.ensure_data_dir_exists()
        target_path = os.path.join(self.data_dir, "last-error.txt")
        with open(target_path, 'w', encoding='utf-8') as f:
            f.write(contents)

    def save_xpath_data(self, data, as_error=False):
        import json
        import zlib

        if as_error:
            target_path = os.path.join(str(self.data_dir), "elements-error.deflate")
        else:
            target_path = os.path.join(str(self.data_dir), "elements.deflate")

        self.ensure_data_dir_exists()

        with open(target_path, 'wb') as f:
            if not isinstance(data, str):
                f.write(zlib.compress(json.dumps(data).encode()))
            else:
                f.write(zlib.compress(data.encode()))
            f.close()

    # Save as PNG, PNG is larger but better for doing visual diff in the future
    def save_screenshot(self, screenshot: bytes, as_error=False):

        if as_error:
            target_path = os.path.join(self.data_dir, "last-error-screenshot.png")
        else:
            target_path = os.path.join(self.data_dir, "last-screenshot.png")

        self.ensure_data_dir_exists()

        with open(target_path, 'wb') as f:
            f.write(screenshot)
            f.close()


    def get_last_fetched_text_before_filters(self):
        import brotli
        filepath = os.path.join(self.data_dir, 'last-fetched.br')

        if not os.path.isfile(filepath) or os.path.getsize(filepath) == 0:
            # If a previous attempt doesnt yet exist, just snarf the previous snapshot instead
            dates = list(self.history.keys())
            if len(dates):
                return self.get_history_snapshot(timestamp=dates[-1])
            else:
                return ''

        with open(filepath, 'rb') as f:
            return(brotli.decompress(f.read()).decode('utf-8'))

    def save_last_text_fetched_before_filters(self, contents):
        import brotli
        filepath = os.path.join(self.data_dir, 'last-fetched.br')
        _brotli_save(contents, filepath, mode=brotli.MODE_TEXT, fallback_uncompressed=False)

    def save_last_fetched_html(self, timestamp, contents):
        self.ensure_data_dir_exists()
        filepath = self.safe_data_path(f"{timestamp}.html.br")
        if not filepath:
            return
        _brotli_save(contents, filepath, mode=None, fallback_uncompressed=True)
        self._prune_last_fetched_html_snapshots()

    def get_fetched_html(self, timestamp):
        import brotli

        filepath = self.safe_data_path(f"{timestamp}.html.br")
        if filepath and os.path.isfile(filepath):
            with open(filepath, 'rb') as f:
                return (brotli.decompress(f.read()).decode('utf-8'))

        return False


    def save_last_fetched_pdf(self, timestamp, contents):
        """Keep the original PDF for a snapshot (the snapshot itself is only the converted text),
        so the newest two versions can be compared. Does nothing unless contents is a PDF."""
        if not isinstance(contents, bytes) or b'%PDF' not in contents[:1024]:
            return
        self.ensure_data_dir_exists()
        filepath = self.safe_data_path(f"{timestamp}.pdf")
        if not filepath:
            return
        self._write_atomic(filepath, contents)
        self._prune_last_fetched_pdf_snapshots()

    def get_fetched_pdf(self, timestamp):
        filepath = self.safe_data_path(f"{timestamp}.pdf")
        if filepath and os.path.isfile(filepath):
            with open(filepath, 'rb') as f:
                return f.read()

        return False

    def _prune_last_fetched_pdf_snapshots(self):
        # Keep only the PDFs of the newest two history entries. Matched by filename rather than by
        # walking the history, so PDFs of entries that history_trim() already removed go too.
        # (Binary history snapshots are named by md5, so a digits-only name is always ours)
        keep = set(str(k) for k in list(self.history.keys())[-2:])
        for f in Path(self.data_dir).glob('*.pdf'):
            # is_file(): a restored backup can bring a directory under such a name, unlink() raises on those
            if f.stem.isdigit() and f.stem not in keep and f.is_file():
                f.unlink(missing_ok=True)

    def _prune_last_fetched_html_snapshots(self):

        dates = list(self.history.keys())
        dates.reverse()

        for index, timestamp in enumerate(dates):
            snapshot_fname = f"{timestamp}.html.br"
            filepath = os.path.join(self.data_dir, snapshot_fname)

            # Keep only the first 2
            if index > 1 and os.path.isfile(filepath):
                os.remove(filepath)


    @property
    def get_browsersteps_available_screenshots(self):
        "For knowing which screenshots are available to show the user in BrowserSteps UI"
        available = []
        for f in Path(self.data_dir).glob('step_before-*.jpeg'):
            step_n=re.search(r'step_before-(\d+)', f.name)
            if step_n:
                available.append(step_n.group(1))
        return available

    def compile_error_texts(self, has_proxies=None):
        """Compile error texts for this watch.
        Accepts has_proxies parameter to ensure it works even outside app context"""
        from flask import url_for, has_request_context
        from markupsafe import Markup

        output = []  # Initialize as list since we're using append
        last_error = self.get('last_error','')

        has_app_context = has_request_context()

        # has app+request context, we can use url_for()
        if has_app_context:
            if last_error:
                # What plugins offer for this error, e.g. another fetcher for a watch that a site blocked
                from changedetectionio.pluggy_interface import collect_watch_list_error_actions
                plugin_links = collect_watch_list_error_actions(self, self._datastore, last_error)
                last_error = safe_jinja.render_fully_escaped(last_error)
                if '403' in last_error:
                    proxies_text = 'Try other proxies/location' if has_proxies else 'Try adding external proxies/locations'
                    proxies_link = f"<a href=\"{url_for('settings.settings_page', uuid=self.get('uuid'))}\">{proxies_text}</a>"
                    if plugin_links:
                        output.append(str(Markup(f"{last_error} - {plugin_links}, or {proxies_link}")))
                    else:
                        output.append(str(Markup(f"{last_error} - {proxies_link}")))
                elif plugin_links:
                    output.append(str(Markup(f"{last_error} - {plugin_links}")))
                else:
                    output.append(str(Markup(last_error)))

            if self.get('last_notification_error'):
                txt = safe_jinja.render_fully_escaped(self.get('last_notification_error'))
                # To what was sent, tried and failed for this watch only
                result = f'<div class="notification-error"><a href="{url_for("settings.notifications.queue", watch=self.get("uuid"))}">{txt}</a></div>'
                output.append(result)

        else:
            # Lo_Fi version - no app context, cant rely on Jinja2 Markup
            if last_error:
                output.append(safe_jinja.render_fully_escaped(last_error))
            if self.get('last_notification_error'):
                output.append(safe_jinja.render_fully_escaped(self.get('last_notification_error')))

        res = "\n".join(output)
        return res


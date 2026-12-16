#!/usr/bin/env python3

import gc
import hashlib
import locale
import os
import queue
import re
import sys
import threading
import time
from pathlib import Path
from threading import Event

import flask_login
import timeago
from blinker import signal
from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask.sessions import SecureCookieSessionInterface
from flask_cors import CORS
from flask_restful import Api, abort

from changedetectionio import worker_pool
from changedetectionio.queue_handlers import NotificationQueue, RecheckPriorityQueue
from changedetectionio.strtobool import strtobool

# Create specific signals for application events
# Make this a global singleton to avoid multiple signal objects
watch_check_update = signal('watch_check_update', doc='Signal sent when a watch check is completed')
from flask_babel import get_locale, gettext, ngettext
from flask_wtf import CSRFProtect
from loguru import logger

from changedetectionio import __version__, queuedWatchMetaData
from changedetectionio.flask_babel_backport import BabelWithPluralBackport
from changedetectionio.api import (
    CreateWatch,
    Import,
    Notifications,
    Spec,
    SystemInfo,
    Tag,
    Tags,
    Watch,
    WatchFavicon,
    WatchHistory,
    WatchHistoryDiff,
    WatchSingleHistory,
)
from changedetectionio.api.Search import Search
from changedetectionio.api.NotificationQueue import NotificationFailedList, NotificationQueueList
from changedetectionio.api.Changes import Changes
from changedetectionio.blueprint.menu_modes import MENU_SIDEBAR_ACTIONMODES, MENU_SIDEBAR_ACTIONMODES_DEFAULT
from changedetectionio.favicon_utils import get_favicon_mime_type
from changedetectionio.model.group_settings import (
    group_time_schedule_limit,
    groups_with_recheck_time,
    recheck_time_group_choice,
)
from changedetectionio.languages import (
    get_available_languages,
    get_flag_for_locale,
    get_language_codes,
    get_timeago_locale,
)

from .thread_supervisor import start_supervised_thread
from .time_handler import default_timezone_name, is_within_schedule

IN_PYTEST = "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ

datastore = None

# Local
ticker_thread = None
extra_stylesheets = []

# Use bulletproof janus-based queues for sync/async reliability
update_q = RecheckPriorityQueue()
notification_q = NotificationQueue()
MAX_QUEUE_SIZE = 5000

app = Flask(__name__, static_url_path="", static_folder="static", template_folder="templates")

# Will be initialized in changedetection_app
socketio_server = None

# Registered before CORS() so that it runs after it: with the API key switched off the API takes anybody's
# request, and with CORS headers on top any web page somebody visits could work it through their browser.
@app.after_request
def no_cors_for_an_api_without_a_key(response):
    if request.path.startswith('/api/') and 'Access-Control-Allow-Origin' in response.headers:
        datastore = app.config.get('DATASTORE')
        if datastore and not datastore.data['settings']['application'].get('api_access_token_enabled'):
            for header in [h for h in response.headers.keys() if h.lower().startswith('access-control-')]:
                del response.headers[header]
    return response


# Other sites' pages may read (in a visitor's browser) only what is made for it: the API, which needs its key
# with every request (the browser extension adds watches this way, from anywhere), and the RSS feeds, which
# need their token. Never the pages of the UI: the settings page has the API key in it (GHSA-99fm-f725-xw79).
# send_wildcard: a plain "*", not the asking site's own address echoed back. Cookies are never allowed with it.
_cors_any_site = {"origins": "*", "send_wildcard": True, "supports_credentials": False}
CORS(app, resources={r"/api/*": _cors_any_site, r"/rss*": _cors_any_site})
from uuid import UUID

from werkzeug.routing import BaseConverter, ValidationError


class StrictUUIDConverter(BaseConverter):
    # Special sentinel values allowed in addition to strict UUIDs
    _ALLOWED_SENTINELS = frozenset({'first'})

    def to_python(self, value: str) -> str:
        if value in self._ALLOWED_SENTINELS:
            return value
        try:
            u = UUID(value)
        except ValueError as e:
            raise ValidationError() from e
        # Reject non-standard formats (braces, URNs, no-hyphens)
        if str(u) != value.lower():
            raise ValidationError()
        return str(u)

    def to_url(self, value) -> str:
        return str(value)


# app setup (once)
app.url_map.converters["uuid_str"] = StrictUUIDConverter

# Flask-Compress handles HTTP compression, Socket.IO compression disabled to prevent memory leak.
# There's also a bug between flask compress and socketio that causes some kind of slow memory leak
# It's better to use compression on your reverse proxy (nginx etc) instead.
if strtobool(os.getenv("FLASK_ENABLE_COMPRESSION")):
    from flask_compress import Compress as FlaskCompress

    app.config['COMPRESS_MIN_SIZE'] = 2096
    app.config['COMPRESS_MIMETYPES'] = [
        'text/html',
        'text/css',
        'text/javascript',
        'application/json',
        'application/javascript',
        'image/svg+xml',
    ]
    # Use gzip only - smaller memory footprint than zstd/brotli (4-8KB vs 200-500KB contexts)
    app.config['COMPRESS_ALGORITHM'] = ['gzip']
    compress = FlaskCompress()
    compress.init_app(app)

app.config['TEMPLATES_AUTO_RELOAD'] = False


# Default to revalidate-always for anything served with send_file(); static_content() then
# opts the fingerprinted asset URLs into real caching (see _fingerprint_static_urls).
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0
app.config.exit = Event()

app.config['NEW_VERSION_AVAILABLE'] = False

if os.getenv('FLASK_SERVER_NAME'):
    app.config['SERVER_NAME'] = os.getenv('FLASK_SERVER_NAME')

# Babel/i18n configuration
#
# BABEL_TRANSLATION_DIRECTORIES is a ';' separated list. For each locale, Flask-Babel loads one
# catalog per directory and merges them in order (Domain.get_translations -> babel
# Translations.merge -> dict.update), so a later directory overrides an earlier one *per message*
# rather than replacing the catalog.
#
# That gives deployments an optional overlay layer: a catalog holding only the handful of msgids
# whose wording needs to differ (branding, or wording that makes no sense for that deployment,
# e.g. instructions to set an ENV var that the operator controls). Every other string in the same
# language still comes from the base catalog, and a language with no overlay file is untouched.
# Because the overlay keys off the upstream msgid, templates keep the upstream string verbatim and
# carry no diff at all.
#
# Absent or empty overlay directory == no behaviour change.
# See changedetectionio/translations_overlay/README.md
_translation_directories = [str(Path(__file__).parent / 'translations')]
_translation_overlay = os.getenv(
    'TRANSLATION_OVERLAY_DIR', str(Path(__file__).parent / 'translations_overlay')
)
if os.path.isdir(_translation_overlay):
    _translation_directories.append(_translation_overlay)
app.config['BABEL_TRANSLATION_DIRECTORIES'] = ';'.join(_translation_directories)
app.config['BABEL_DEFAULT_LOCALE'] = 'en_GB'

# Session configuration
# NOTE: Flask session (for locale, etc.) is separate from Flask-Login's remember-me cookie
# - Flask session stores data like session['locale'] in a signed cookie
# - Flask-Login's remember=True creates a separate authentication cookie
# - Setting PERMANENT_SESSION_LIFETIME controls how long the Flask session cookie lasts
from datetime import timedelta

app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=3650)  # ~10 years (effectively unlimited)
# Say it rather than rely on each browser's default: the login cookies are not sent on requests made by other sites
# (a link someone follows to here still carries them).
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['REMEMBER_COOKIE_SAMESITE'] = 'Lax'

# app.config["EXPLAIN_TEMPLATE_LOADING"] = True


app.jinja_env.add_extension('jinja2.ext.loopcontrols')


# Configure Jinja2 to search for templates in plugin directories
def _configure_plugin_templates():
    """Configure Jinja2 loader to include plugin template directories."""
    from jinja2 import ChoiceLoader, FileSystemLoader

    from changedetectionio.pluggy_interface import get_plugin_template_paths

    # Get plugin template paths
    plugin_template_paths = get_plugin_template_paths()

    if plugin_template_paths:
        # Create a ChoiceLoader that searches app templates first, then plugin templates
        loaders = [app.jinja_loader]  # Keep the default app loader first
        for path in plugin_template_paths:
            loaders.append(FileSystemLoader(path))

        app.jinja_loader = ChoiceLoader(loaders)
        logger.info(
            f"Configured Jinja2 to search {len(plugin_template_paths)} plugin template directories"
        )


# Configure plugin templates (called after plugins are loaded)
_configure_plugin_templates()
csrf = CSRFProtect()
csrf.init_app(app)

# Locale for correct presentation of prices etc.
#
# Deliberately NOT locale.LC_ALL - LC_COLLATE must stay in the "C" locale.
#
# elementpath implements the XPath string functions on top of locale.strxfrm:
#
#     def contains(self, a, b):  return self.strxfrm(b) in self.strxfrm(a)
#
# Under LC_COLLATE=C, strxfrm() is the identity function and that substring test means what it
# says. Under any real locale it returns a binary collation key, and a substring of a collation
# key is not the collation key of the substring - so contains(), starts-with(), ends-with() and
# substring-before/after() silently return false for EVERY input. Every xPath filter using
# contains() then matches nothing and the watch reports "no filters were found" on a page whose
# HTML plainly contains the target (#4437).
#
# That stayed hidden until the image actually generated its locales: before then this call raised
# locale.Error, we logged a warning and stayed in C. Once en_US.UTF-8 existed the call succeeded
# and took LC_COLLATE with it. Setting the presentation categories individually keeps what this
# block is for - 1234567 still renders as "1,234,567" - without touching collation.
#
# Per XPath 3.1 the default collation is codepoint and must not consult LC_COLLATE at all, so
# this is arguably an elementpath bug; html_tools.xpath_filter() pins the collation explicitly as
# well, so a filter is correct even if an operator sets LC_COLLATE themselves.
default_locale = locale.getdefaultlocale()
logger.info(f"System locale default is {default_locale}")
for _category in (locale.LC_CTYPE, locale.LC_NUMERIC, locale.LC_MONETARY, locale.LC_TIME):
    try:
        locale.setlocale(_category, default_locale)
    except locale.Error:
        logger.warning(f"Unable to set locale {default_locale} for category {_category}, "
                       f"locale is not installed maybe?")

watch_api = Api(app, decorators=[csrf.exempt])


def init_app_secret(datastore_path):
    secret = ""

    path = os.path.join(datastore_path, "secret.txt")

    try:
        with open(path, encoding='utf-8') as f:
            secret = f.read()

    except FileNotFoundError:
        import secrets

        with open(path, "w", encoding='utf-8') as f:
            secret = secrets.token_hex(32)
            f.write(secret)

    return secret


def selected_skin_id():
    """The id of the skin this page is drawn with: the one in Settings, unless this browser asked for another.

    `?skin=<id>` on any page is for looking at the app in another skin without changing the setting
    (`?skin=default`, or empty, is the built-in look). It is remembered in this browser's session cookie, so the
    pages that follow keep it; a `?skin=` in the address always wins over what is remembered, and asking for
    the skin that is the setting anyway forgets it. Only ever a choice between the skins that are installed
    here and pass their checks: anything else is ignored. Nothing is saved to the datastore.
    """
    from flask import has_request_context, session
    saved = datastore.data['settings']['application'].get('ui', {}).get('skin') or None
    if not has_request_context():
        return saved
    # Asked many times for one page (every row of the watch list asks), worked out once
    if hasattr(request, '_skin_id'):
        return request._skin_id

    from changedetectionio import skins

    def checked(asked):
        """(True, id or None for the built-in look) for something that may be shown, else (False, None)."""
        if asked in ('', skins.DEFAULT_SKIN_ID):
            return True, None
        # skin_etag: a well-formed id of a file that is there. load_skin: and it passes every check.
        try:
            if isinstance(asked, str) and skins.skin_etag(asked) and skins.load_skin(asked):
                return True, asked
        except skins.SkinError:
            pass
        return False, None

    skin_id = saved
    if 'skin' in request.args:
        ok, asked = checked(request.args.get('skin', ''))
        if ok:
            skin_id = asked
            if asked == saved:
                session.pop('skin', None)
            else:
                session['skin'] = asked or skins.DEFAULT_SKIN_ID
        elif 'skin' in session:
            ok, remembered = checked(session['skin'])
            skin_id = remembered if ok else saved
    elif 'skin' in session:
        # Checked again each time: the skin may have been removed since
        ok, remembered = checked(session['skin'])
        if ok:
            skin_id = remembered
        else:
            session.pop('skin', None)
    request._skin_id = skin_id
    return skin_id


def _selected_skin_layout():
    """The layout switches of the skin this page is drawn with (skins.skin_layout).

    Every row of the watch list asks, twice, and each answer looks at the skin's files on disk to see whether they
    changed: worked out once for a page, like selected_skin_id() above.
    """
    from flask import has_request_context
    from changedetectionio import skins
    if not has_request_context():
        return skins.skin_layout(selected_skin_id())
    if not hasattr(request, '_skin_layout'):
        request._skin_layout = skins.skin_layout(selected_skin_id())
    return request._skin_layout


@app.template_global()
def watchlist_status_column():
    """Whether the watch list has its Status column: the `watchlist_status_column` UI setting, 'on' or 'off'.

    Left at its default ('') the selected skin says (`layout.watchlist_status_column`), and without
    a skin the default look's own file, where it is on. Asked by the list's header and by each row, which is
    also rendered on its own for the realtime updates, so both always agree.
    """
    ui = datastore.data['settings']['application'].get('ui', {})
    if ui.get('watchlist_status_column') in ('on', 'off'):
        return ui['watchlist_status_column'] == 'on'
    return _selected_skin_layout().get('watchlist_status_column') is True


@app.template_global()
def skin_layout_on(name):
    """Whether `name` is switched on (skins.LAYOUT_SWITCHES): by the selected skin, or with none by the default look's own file.

    For the switches that change what a template renders. Asked by the watch list row too, which is also
    rendered on its own for the realtime updates.
    """
    return _selected_skin_layout().get(name) is True


@app.template_global()
def skin_layout_classes():
    """One class for each switch that is on ("layout-button-icons"), for the <html> element: what a stylesheet acts on."""
    layout = _selected_skin_layout()
    return ' '.join('layout-' + name.replace('_', '-') for name, on in layout.items() if on is True)


@app.template_global()
def get_darkmode_state():
    # No cookie means the user never toggled the theme - 'auto' lets the CSS follow
    # the device's prefers-color-scheme. The cookie, once set, always wins.
    css_dark_mode = request.cookies.get('css_dark_mode')
    if not css_dark_mode:
        return 'auto'
    try:
        return 'true' if strtobool(css_dark_mode) else 'false'
    except ValueError:
        return 'auto'


@app.template_global()
def get_css_version():
    """Cache-busting token for static assets.

    Changes on every upgrade (so browsers refetch CSS/JS) but is not the raw
    version string - the raw version was leaking to anonymous visitors on the
    login page via `?v=x.y.z`, which allows exposed instances to be fingerprinted
    for known-vulnerable releases (#2190). Salted with the per-installation
    app_guid so it can't be reversed to the version.
    """
    salt = datastore.data.get('app_guid', '') if datastore else ''
    return hashlib.sha256(f"{salt}{__version__}".encode()).hexdigest()[:10]


# Static groups that are plain files on disk under changedetectionio/static/<group>/ - the
# same bytes for every visitor, so they can be fingerprinted and cached hard. Deliberately
# excludes the dynamic groups handled inside static_content() ('screenshot', 'favicon',
# 'visual_selector_data', 'plugin'), which are per-watch and/or password protected.
STATIC_CACHEABLE_GROUPS = frozenset(['favicons', 'images', 'js', 'styles'])

# How long a fingerprint is trusted before the file is stat()ed again. The lookup sits in the
# hot path (one watch-list render emits hundreds of asset url_for() calls) so it can't stat
# per URL, but the URLs we hand out are served `immutable` - an edited .js/.css that never
# re-fingerprinted would be pinned in the browser for a year. A few seconds of staleness is
# the compromise: invisible in production (files only change on upgrade, and the container
# restarts) and self-correcting while developing.
STATIC_FINGERPRINT_TTL = 10.0
_static_fingerprints = {}
_static_fingerprints_expires = 0.0


def get_static_fingerprint(group, filename):
    """Short token identifying this exact revision of a static file, for `?v=` cache busting.

    Built from the file's own mtime+size rather than get_css_version()'s app-version token:
    a version-wide token silently serves a stale asset whenever content changes without a
    release (local dev, a patched image, a rebuilt styles.css), which is not survivable once
    the response says `immutable`. Returns '' when the file can't be stat()ed, so the request
    stays unversioned (and revalidating) rather than being pinned under a made-up token.
    """
    global _static_fingerprints_expires

    now = time.monotonic()
    if now > _static_fingerprints_expires:
        _static_fingerprints.clear()
        _static_fingerprints_expires = now + STATIC_FINGERPRINT_TTL

    key = (group, filename)
    token = _static_fingerprints.get(key)
    if token is None:
        try:
            st = os.stat(os.path.join(app.static_folder, group, filename))
            token = f"{int(st.st_mtime)}-{st.st_size}"
        except OSError:
            token = ''
        _static_fingerprints[key] = token

    return token


@app.url_defaults
def _fingerprint_static_urls(endpoint, values):
    """Pin every static asset URL to the revision of the file it resolves to.

    Doing it here rather than in the templates means an asset can't be added without its
    cache-buster - the `?v=` is what lets static_content() answer with a year-long
    `immutable` instead of making the browser revalidate on every page load.
    """
    if endpoint != 'static_content' or 'v' in values:
        return

    if values.get('group') in STATIC_CACHEABLE_GROUPS:
        token = get_static_fingerprint(values['group'], values.get('filename', ''))
        if token:
            values['v'] = token


class PublicStaticAssetSessionInterface(SecureCookieSessionInterface):
    """Keeps "Vary: Cookie" and the session cookie refresh off public static asset responses.

    Flask tags any response whose session was touched with "Vary: Cookie", and flask_login's
    auth check touches it on every single request. Since Flask 3.1.3 the request context sets
    `session.accessed` itself, so a view or an after_request hook can't opt out - the header is
    added in save_session(), which runs last. It has to go for the files marked by
    static_content(): our session cookie is permanent and re-signed (fresh timestamp) on every
    response, so the Cookie request header keeps changing, and a browser honouring
    "Vary: Cookie" would then miss its cache on every asset of every page load - the immutable
    caching would never be used at all. Nothing in those groups depends on the session.
    """

    def save_session(self, app, session, response):
        public_asset = g.get('public_static_asset', False)

        if public_asset and not session.modified:
            # Same bytes for every visitor and nothing to persist: skip the cookie refresh
            # and the Vary entirely.
            return

        super().save_session(app, session, response)

        if public_asset and 'Set-Cookie' in response.headers:
            # Shouldn't happen (these requests don't write to the session), but if something
            # ever does, the response now carries one visitor's cookie - it must not be stored
            # by a shared cache under the long-lived header static_content() just set.
            response.cache_control.public = False
            response.cache_control.private = True


app.session_interface = PublicStaticAssetSessionInterface()


@app.template_global()
def browser_config_locked():
    """True when LOCKED_BROWSER_CONFIG is set: the /settings/browsers page is still listed and you can
    still choose the default browser, but adding / editing / removing browser configs is
    disabled - the add/edit/remove buttons are hidden and those routes reject the request.
    Loading and using browsers.json is unaffected."""
    return bool(strtobool(os.getenv('LOCKED_BROWSER_CONFIG', 'False')))


@app.template_global()
def notification_queued_count():
    """How many notifications are waiting to be sent: "Activity (n)" on the notification pages' tabs. A function
    the two templates that show it call, not a value worked out for every page."""
    from changedetectionio import notification_delivery
    handler = notification_delivery.get_handler()
    return handler.queued_count() if handler else 0


@app.template_global()
def notification_failed_total():
    """How many notifications are in the failed list: "Failed (n)" on the notification pages' tabs."""
    from changedetectionio import notification_delivery
    handler = notification_delivery.get_handler()
    return handler.failed_total() if handler else 0


@app.template_global('filtered_action_url')
def _filtered_action_url(endpoint, **overrides):
    """Build a URL to `endpoint` carrying the CURRENT watch-list filters (query args)
    with `overrides` merged in. Used so filter links compose AND so list actions
    (mark-all-viewed, recheck-all) act on exactly the filtered view, not everything.
    Keys set to None/''/0 are dropped, and pagination always resets.

    The selected groups are spelled out in it, also when they are only remembered (no ?tag in this page's
    address), and tag=None is an explicit `tag=`: "All", which also forgets the remembered ones."""
    from changedetectionio.blueprint.watchlist import filters as wl_filters
    args = request.args.to_dict()
    for key in ('page', 'tag', 'tag_match'):
        args.pop(key, None)
    selected = wl_filters.group_query_args(datastore, request.args)
    no_groups = 'tag' in overrides and not overrides['tag']
    tags = overrides.pop('tag') if 'tag' in overrides else selected['tag']
    tags = [tags] if isinstance(tags, str) else list(tags or [])
    tag_match = overrides.pop('tag_match') if 'tag_match' in overrides else selected['tag_match']
    args.update(overrides)
    args = {k: v for k, v in args.items() if v not in (None, '', 0, '0')}
    if tags or no_groups:
        args['tag'] = tags or ''
    if tag_match and len(tags) > 1:
        args['tag_match'] = tag_match
    return url_for(endpoint, **args)


@app.template_global('filter_url')
def _filter_url(**overrides):
    """Watch-list filter link (shorthand for filtered_action_url('watchlist.index'))."""
    return _filtered_action_url('watchlist.index', **overrides)


@app.template_global()
def get_active_skin():
    """The selected skin as {'id', 'etag', 'brand', 'layout', 'stylesheet'}, or None for the built-in look.

    None too when the setting names a skin whose file is gone (or was never a skin id), so a
    stale setting leaves the page exactly as it is without a skin.
    """
    skin_id = selected_skin_id()
    if not skin_id:
        return None

    from changedetectionio import skins
    etag = skins.skin_etag(skin_id)
    if not etag:
        return None
    # Its own name and images, when it has any. A skin that does not pass its checks brands nothing
    brand = None
    # The stylesheet a package's skin brings, as {'file', 'etag'} for the <link> in base.html
    stylesheet = None
    # The font files it wants fetched ahead of the page being drawn
    preload_fonts = []
    try:
        skin = skins.load_skin(skin_id)
        preload_fonts = [font['file'] for font in skin.get('fonts') or [] if font.get('preload')]
        if skin.get('stylesheet') and skins.skin_asset_etag(skin_id, skin['stylesheet']):
            stylesheet = {'file': skin['stylesheet'], 'etag': skins.skin_asset_etag(skin_id, skin['stylesheet'])}
        declared = skin.get('brand') or {}
        if any(declared.values()):
            # title: what to call the install where there is no logo to show, and the logo's alt text
            brand = dict(declared, title=declared.get('name') or skin['name'])
    except skins.SkinError:
        pass
    # The switches it sets (see skins.LAYOUT_SWITCHES), for the ones the page's stylesheet acts on
    return {'id': skin_id, 'etag': etag, 'brand': brand, 'layout': skins.skin_layout(skin_id), 'stylesheet': stylesheet,
            'preload_fonts': preload_fonts}


@app.template_global()
def get_sidebar_mode_class():
    """Body class(es) that drive the left-rail behaviour (see parts/_action_sidebar.scss).

    Only the modes offered by MENU_SIDEBAR_ACTIONMODES are honoured - anything else in the
    datastore (a stale value from an older release, hand-edited JSON) falls back to
    MENU_SIDEBAR_ACTIONMODES_DEFAULT rather than leaking through as a body class.

    'expandable'      -> icon-only rail, rolls out over the content on hover/focus
    'pinned-expanded' -> rail always expanded, labels visible at rest
    'minimal'         -> icon-only rail that never expands
    """

    # 'actionsidebar-minimal'   - collapsed icon rail (hover-to-expand lives in CSS + static/js/sidebar.js)
    # 'actionsidebar-no-expand' - opts that rail out of hover-to-expand
    # 'actionside-bar-on'       - always-open rail
    # 'actionsidebar-expanded'- expanded logo/stats block
    body_classes = {
        'expandable': 'actionsidebar-minimal',
        'pinned-expanded': 'actionside-bar-on actionsidebar-expanded',
        'minimal': 'actionsidebar-minimal actionsidebar-no-expand',
    }

    mode = datastore.data['settings']['application'].get('ui', {}).get('sidebar_mode')
    if mode not in {choice for choice, _label in MENU_SIDEBAR_ACTIONMODES} or mode not in body_classes:
        mode = MENU_SIDEBAR_ACTIONMODES_DEFAULT

    return body_classes[mode]


@app.template_global()
def get_blueprint_class():
    """Body class for the currently-executing blueprint, e.g. 'blueprint-watchlist'
    or 'blueprint-ui-ui_queue' (dots → dashes), so CSS can target a section. Empty
    when there's no blueprint (e.g. an error page)."""
    bp = request.blueprint or ''
    return ('blueprint-' + bp.replace('.', '-')) if bp else ''


@app.template_global()
def get_socketio_path():
    """Generate the correct Socket.IO path prefix for the client"""
    # If behind a proxy with a sub-path, we need to respect that path
    prefix = ""
    if os.getenv('USE_X_SETTINGS') and 'X-Forwarded-Prefix' in request.headers:
        prefix = request.headers['X-Forwarded-Prefix']

    # Socket.IO will be available at {prefix}/socket.io/
    return prefix


@app.template_global('is_safe_valid_url')
def _is_safe_valid_url(test_url):
    from .validate_url import is_safe_valid_url

    return is_safe_valid_url(test_url)


@app.template_global('watch_list_extra_text')
def _watch_list_extra_text(watch):
    from .plugin_settings import collect_watch_list_extra_text

    return collect_watch_list_extra_text(watch)


@app.template_global('get_html_head_extras')
def _get_html_head_extras():
    from .pluggy_interface import collect_html_head_extras

    return collect_html_head_extras()


@app.template_filter('format_price')
def _jinja2_filter_format_price(value: float, currency: str = '') -> str:
    """A price in the visitor's language with the currency's own decimal places (ISO 4217, #4615),
    e.g. 12345 JPY -> ¥12,345, 1234.5 USD -> $1,234.50, 1234.5 EUR in German -> 1.234,50 €.

    The visitor's UI language, not the server's locale, which is one setting for everyone on the instance.
    Without a known ISO 4217 code (empty, or something odd the page had) it's the number with two decimals,
    followed by whatever currency text there was. static/js/restock-price-graph.js fmtPrice() does the same."""
    from babel.numbers import format_currency, format_decimal, is_currency
    ui_locale = get_locale() or app.config['BABEL_DEFAULT_LOCALE']
    code = (currency or '').strip().upper()
    if code and is_currency(code):
        return format_currency(value, code, locale=ui_locale)
    number = format_decimal(value, format='#,##0.00', locale=ui_locale)
    return f"{number} {currency}" if currency else number


@app.template_filter('format_count_capped')
def _jinja2_filter_format_count_capped(value, cap=999) -> str:
    """A count for a small badge: '999+' past the cap, so the badge never outgrows its place. Same rule in realtime.js."""
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return str(value)
    return f"{cap}+" if number > cap else str(number)


@app.template_filter('format_int_locale')
def _jinja2_filter_format_int_locale(value) -> str:
    "Locale-grouped integer, e.g. 1000 -> 1,000 (no decimals — for counts)"
    return locale.format_string("%d", int(value), grouping=True)


@app.template_filter('regex_search')
def _jinja2_filter_regex_search(value, pattern):
    import re

    return re.search(pattern, str(value)) is not None


@app.template_global('is_checking_now')
def _watch_is_checking_now(watch_obj, format="%Y-%m-%d %H:%M:%S"):
    return worker_pool.is_watch_running(watch_obj['uuid'])


@app.template_global('get_watch_queue_position')
def _get_watch_queue_position(watch_obj):
    """Get the position of a watch in the queue"""
    uuid = watch_obj['uuid']
    return update_q.get_uuid_position(uuid)


@app.template_global('get_current_worker_count')
def _get_current_worker_count():
    """Get the current number of operational workers"""
    return worker_pool.get_worker_count()


@app.template_global('get_worker_status_info')
def _get_worker_status_info():
    """Get detailed worker status information for display"""
    status = worker_pool.get_worker_status()
    running_uuids = worker_pool.get_running_uuids()

    return {
        'count': status['worker_count'],
        'type': status['worker_type'],
        'active_workers': len(running_uuids),
        'processing_watches': running_uuids,
        'loop_running': status.get('async_loop_running', None),
    }


# We use the whole watch object from the store/JSON so we can see if there's some related status in terms of a thread
# running or something similar.
@app.template_filter('format_last_checked_time')
def _jinja2_filter_datetime(watch_obj, format="%Y-%m-%d %H:%M:%S"):
    if watch_obj['last_checked'] == 0:
        return gettext('Not yet')

    short = datastore.data['settings']['application'].get('ui', {}).get('timeago_format') == 'short'
    locale = get_timeago_locale(str(get_locale()), short=short)
    try:
        return timeago.format(int(watch_obj['last_checked']), time.time(), locale)
    except:
        # Fallback to English if locale not supported by timeago
        return timeago.format(
            int(watch_obj['last_checked']), time.time(), 'en_short' if short else 'en'
        )


@app.template_global('page_direction')
def page_direction(locale=None):
    """'ltr' or 'rtl', for the dir attribute of the page, given the language it is in (base.html gives the
    same get_locale() that it prints as the page's lang).

    Settings > UI "Text direction": 'auto' (the default) is the direction of the language the page is in, as
    Babel knows it from the Unicode data (Arabic, Hebrew, Persian... are 'rtl'); 'ltr' and 'rtl' are that
    direction whatever the language. `?dir=rtl` or `?dir=ltr` in the
    address is for looking at one page the other way round, and nothing is kept of it.
    """
    from flask import has_request_context
    if has_request_context() and request.args.get('dir') in ('ltr', 'rtl'):
        return request.args.get('dir')

    mode = datastore.data['settings']['application'].get('ui', {}).get('text_direction') or 'auto'
    if mode in ('ltr', 'rtl'):
        return mode
    if not has_request_context():
        return 'ltr'
    try:
        from babel import Locale
        direction = Locale.parse(str(locale or get_locale())).text_direction
    except Exception:
        # Not a locale Babel knows
        return 'ltr'
    return direction if direction in ('ltr', 'rtl') else 'ltr'


@app.template_global('timeago_wording')
def _jinja2_timeago_wording():
    """The table of words behind the two filters around this, for the page's script (see languages.timeago_wording)"""
    from changedetectionio.languages import timeago_wording
    short = datastore.data['settings']['application'].get('ui', {}).get('timeago_format') == 'short'
    return timeago_wording(str(get_locale()), short=short)


@app.template_filter('format_timestamp_timeago')
def _jinja2_filter_datetimestamp(timestamp, format="%Y-%m-%d %H:%M:%S"):
    if not timestamp:
        return gettext('Not yet')

    short = datastore.data['settings']['application'].get('ui', {}).get('timeago_format') == 'short'
    locale = get_timeago_locale(str(get_locale()), short=short)
    try:
        return timeago.format(int(timestamp), time.time(), locale)
    except:
        # Fallback to English if locale not supported by timeago
        return timeago.format(int(timestamp), time.time(), 'en_short' if short else 'en')


@app.template_filter('pagination_slice')
def _jinja2_filter_pagination_slice(arr, skip):
    per_page = datastore.data['settings']['application'].get('pager_size', 50)
    if per_page:
        return arr[skip : skip + per_page]

    return arr


@app.template_filter('format_seconds_ago')
def _jinja2_filter_seconds_precise(timestamp):
    if timestamp == False:
        return gettext('Not yet')

    return format(int(time.time() - timestamp), ',d')


@app.template_filter('format_duration')
def _jinja2_filter_format_duration(seconds):
    """Format a duration in seconds into human readable string like '5 days, 3 hours, 30 minutes'"""
    from datetime import timedelta

    if not seconds or seconds < 0:
        return gettext('0 seconds')

    td = timedelta(seconds=int(seconds))

    # Calculate components
    years = td.days // 365
    remaining_days = td.days % 365
    months = remaining_days // 30
    remaining_days = remaining_days % 30
    weeks = remaining_days // 7
    days = remaining_days % 7

    hours = td.seconds // 3600
    minutes = (td.seconds % 3600) // 60
    secs = td.seconds % 60

    # Build parts list
    parts = []
    if years > 0:
        parts.append(f"{years} {ngettext('year', 'years', years)}")
    if months > 0:
        parts.append(f"{months} {ngettext('month', 'months', months)}")
    if weeks > 0:
        parts.append(f"{weeks} {ngettext('week', 'weeks', weeks)}")
    if days > 0:
        parts.append(f"{days} {ngettext('day', 'days', days)}")
    if hours > 0:
        parts.append(f"{hours} {ngettext('hour', 'hours', hours)}")
    if minutes > 0:
        parts.append(f"{minutes} {ngettext('minute', 'minutes', minutes)}")
    if secs > 0 or not parts:
        parts.append(f"{secs} {ngettext('second', 'seconds', secs)}")

    return ", ".join(parts)

@app.template_filter('watch_fetcher_engine')
def _jinja2_filter_watch_fetcher_engine(watch):
    """Resolve a watch to the concrete engine that will fetch it (honours group override,
    browser-config id, 'system'), so the watchlist status icon matches by engine name."""
    from changedetectionio.model.browser_config import resolve_watch_fetcher_engine
    return resolve_watch_fetcher_engine(watch, datastore)


def _status_icon_html(icon_data, title=None):
    """<img class="status-icon"> for browser_icon_data()'s answer ('' for none). `title`
    replaces the icon's own tooltip."""
    from flask import url_for
    from markupsafe import Markup, escape

    if not (icon_data and isinstance(icon_data, dict)):
        return ''
    # 'group' is the static group the file is served from, e.g. 'plugin' for a plugin's own files
    group = icon_data.get('group', 'images')
    try:
        src = url_for('static_content', group=group, filename=icon_data['filename'])
    except Exception:
        # Endpoint not registered yet: build the URL by hand, respecting APPLICATION_ROOT
        from flask import request
        app_root = request.script_root if hasattr(request, 'script_root') else ''
        src = f"{app_root}/static/{group}/{icon_data['filename']}"
    style = Markup(' style="{}"').format(icon_data['style']) if icon_data.get('style') else ''
    return Markup('<img class="status-icon" src="{}" alt="{}" title="{}"{}>').format(
        src, escape(icon_data.get('alt', '')), escape(title or icon_data.get('title', '')), style)


@app.template_filter('watch_browser_status_icon')
def _jinja2_filter_watch_browser_status_icon(watch):
    """Status icon HTML for the browser a watch effectively uses - honours group override,
    named browser config, and the browser it launches (firefox/webkit). The icon comes from the
    fetcher (browser_icon_data), the title names the browser config (if named) or the built-in
    browser."""
    from changedetectionio.model.browser_config import browser_icon_data, resolve_watch_browser_display

    d = resolve_watch_browser_display(watch, datastore)
    _entry, engine, cfg = watch.browser_config_store.engine_and_config(watch.get_fetch_backend)
    icon = browser_icon_data(engine, cfg)
    if not icon:
        return ''

    title = str(d['label'] or d['engine'])
    if d['browser_type']:
        title = f"{title} ({d['browser_type'].lower()})"
    if d['group_title']:
        title = f"{title} — from group {d['group_title']}"
    return _status_icon_html(icon, title=title)


@app.template_global('watch_list_extra_text')
def _watch_list_extra_text(watch):
    from changedetectionio.pluggy_interface import collect_watch_list_extra_text

    return collect_watch_list_extra_text(watch)


@app.template_filter('browser_anchor')
def _jinja2_filter_browser_anchor(config_id):
    """The #anchor of a browser the user added on the /settings/browsers page ('' if it isn't one)."""
    from changedetectionio.model.browser_config import browser_anchors
    return browser_anchors(datastore).get(config_id, '')


@app.template_filter('browser_choice_icon')
def _jinja2_filter_browser_choice_icon(selected):
    """Icon HTML for one choice of a watch's Browser picker - a fetcher name, a saved browser's
    id, or 'system' (the icon of the current default browser). '' when it has none."""
    from changedetectionio.model.browser_config import browser_selector_icon_data
    return _status_icon_html(browser_selector_icon_data(datastore, selected))


@app.template_filter('fetcher_status_icons')
def _jinja2_filter_fetcher_status_icons(fetcher_name, browser_config=None):
    """Status icon HTML for a fetcher (built-in or plugin), or for one browser built on it when
    its `browser_config` (FetcherConfig or dict) is passed - see browser_icon_data().

    Args:
        fetcher_name: The fetcher name (e.g., 'html_webdriver', 'html_js_zyte')
        browser_config: optional, the config of the browser variation being shown

    Returns:
        str: HTML for the icon, '' when the fetcher has none
    """
    from changedetectionio.model.browser_config import browser_icon_data
    return _status_icon_html(browser_icon_data(fetcher_name, browser_config))


@app.template_filter('sanitize_tag_class')
def _jinja2_filter_sanitize_tag_class(tag_title):
    """Sanitize a tag title to create a valid CSS class name.
    Args:
        tag_title: The tag title string

    Returns:
        str: A sanitized string suitable for use as a CSS class name
    """
    #
    tag_class_name = hashlib.sha256(tag_title.encode('utf-8')).hexdigest()[:16]
    return tag_class_name if tag_class_name else 'tag'


# Import login_optionally_required from auth_decorator
from changedetectionio.auth_decorator import (
    SHARED_DIFF_READ_ONLY_ENDPOINTS,
    login_optionally_required,
)


USER_ID_FINGERPRINT_SEPARATOR = '|'


def password_fingerprint():
    """Identifies the password that is set right now, without revealing anything about it (cookies are
    signed, not encrypted). Changes whenever the password is changed, removed or set again, and when every
    session is logged out (log_out_all_sessions())."""
    import hmac

    application = datastore.data['settings']['application']
    current_password = os.getenv("SALTED_PASS") or application.get('password') or ''
    # Only there once "Log out all sessions" was used, so the cookies of an installation that never did stay as they are
    nonce = application.get('login_sessions_nonce')
    signed = f"{current_password}{USER_ID_FINGERPRINT_SEPARATOR}{nonce}" if nonce else str(current_password)
    return hmac.new(str(app.secret_key).encode('utf-8'), signed.encode('utf-8'), hashlib.sha256).hexdigest()


def log_out_all_sessions():
    """Every login cookie there is stops working, the one of whoever asks included: the fingerprint they carry
    is not the current one any more. The password stays as it is."""
    import secrets
    from changedetectionio import login_sessions

    application = datastore.data['settings']['application']
    application['login_sessions_nonce'] = secrets.token_hex(16)
    # (KEEP_OLD_SESSIONS: the cookies from before logins carried a fingerprint end here too)
    application.pop('password_marker_at_login_fingerprint_upgrade', None)
    datastore.commit()
    login_sessions.clear(datastore.datastore_path, password_fingerprint())
    # Realtime connections were let in by those logins
    from changedetectionio.realtime.socket_server import disconnect_all_clients
    disconnect_all_clients(app)


# When nobody is logged in Flask-Login's current_user is set to an AnonymousUser object.
class User(flask_login.UserMixin):
    id = None

    def set_password(self, password):
        return True

    def get_user(self, email="defaultuser@changedetection.io"):
        return self

    def is_authenticated(self):
        return True

    def is_active(self):
        return True

    def is_anonymous(self):
        return False

    def get_id(self):
        # Stored in the session and "remember me" cookies. Carrying the password's fingerprint means
        # every cookie issued for an earlier password stops working when the password changes.
        return f"{self.id}{USER_ID_FINGERPRINT_SEPARATOR}{password_fingerprint()}"

    # Compare given password against JSON store or Env var
    def check_password(self, password):
        import base64
        import hashlib

        # Can be stored in env (for deployments) or in the general configs
        raw_salt_pass = os.getenv("SALTED_PASS", False)

        if not raw_salt_pass:
            raw_salt_pass = datastore.data['settings']['application'].get('password')

        raw_salt_pass = base64.b64decode(raw_salt_pass)
        salt_from_storage = raw_salt_pass[:32]  # 32 is the length of the salt

        # Use the exact same setup you used to generate the key, but this time put in the password to check
        new_key = hashlib.pbkdf2_hmac(
            'sha256',
            password.encode('utf-8'),  # Convert the password to bytes
            salt_from_storage,
            100000,
        )
        new_key = salt_from_storage + new_key

        # Constant-time, so how long the comparison takes says nothing about how much of it matched
        import hmac
        return hmac.compare_digest(new_key, raw_salt_pass)

    pass


def clean_startup_state(datastore):
    """One-shot validation/repair of persisted settings at app startup.

    Runs once when the app boots (after the datastore is loaded and fetchers are registered).
    Keeps stale/invalid persisted config from silently breaking runtime behaviour. Add further
    startup repairs here as needed.
    """
    # If the global default fetch method points at a fetcher that is no longer available
    # (e.g. a browser plugin like 'cloakbrowser' that was set as default and then uninstalled),
    # fall back to 'html_requests'. Otherwise the settings UI shows no selected default and
    # watches set to "System settings default" silently resolve to requests at fetch time
    # (and break for browser-steps watches).
    try:
        from changedetectionio import content_fetchers

        valid_fetchers = {name for name, _desc in content_fetchers.available_fetchers()}
        # A user browser-config id is also a valid default (it maps to an engine).
        valid_fetchers |= set(datastore.browser_config_store.all().keys())
        cur_default = datastore.data['settings']['application'].get('fetch_backend')
        if cur_default and cur_default != 'system' and cur_default not in valid_fetchers:
            logger.warning(
                f"Configured default fetch_backend '{cur_default}' is not an available fetcher "
                f"(plugin uninstalled?) - resetting default to 'html_requests'."
            )
            datastore.data['settings']['application']['fetch_backend'] = 'html_requests'
    except Exception as e:
        logger.error(f"clean_startup_state: could not validate default fetch_backend: {e}")


def changedetection_app(config=None, datastore_o=None):
    logger.trace("TRACE log is enabled")

    global datastore, socketio_server
    datastore = datastore_o

    # Where the app's own register_skins looks for the skins of this install
    from changedetectionio import skins
    skins.use_datastore(datastore_o.datastore_path)

    # Set datastore reference in notification queue for all_muted checking
    notification_q.set_datastore(datastore)
    # How notifications are kept until they are sent (the file queue, or NOTIFICATION_QUEUE_HANDLER=minimum)
    from changedetectionio import notification_delivery
    notification_delivery.init_handler(datastore, notification_q)

    # One-shot validation/repair of persisted settings that may have gone stale between runs.
    clean_startup_state(datastore)

    # Import and create a wrapper for is_safe_url that has access to app
    from changedetectionio.is_safe_url import is_safe_url as _is_safe_url

    def is_safe_url(target):
        """Wrapper for is_safe_url that passes the app instance"""
        return _is_safe_url(target, app)

    # so far just for read-only via tests, but this will be moved eventually to be the main source
    # (instead of the global var)
    app.config['DATASTORE'] = datastore_o

    # Store batch mode flag to skip background threads when running in batch mode
    app.config['batch_mode'] = config.get('batch_mode', False) if config else False

    # Store the signal in the app config to ensure it's accessible everywhere
    app.config['watch_check_update_SIGNAL'] = watch_check_update

    login_manager = flask_login.LoginManager(app)
    login_manager.login_view = 'login'
    app.secret_key = init_app_secret(config['datastore_path'])

    # Initialize Flask-Babel for i18n support
    available_languages = get_available_languages()
    language_codes = get_language_codes()

    _locale_aliases = {
        'zh-TW': 'zh_Hant_TW',  # Traditional Chinese: browser sends zh-TW, we use zh_Hant_TW
        'zh_TW': 'zh_Hant_TW',  # Also handle underscore variant
    }
    _locale_match_list = language_codes + list(_locale_aliases.keys())

    def get_locale():
        # 1. Try to get locale from session (user explicitly selected)
        if 'locale' in session:
            return session['locale']

        # 2. Fall back to Accept-Language header
        browser_locale = request.accept_languages.best_match(_locale_match_list)
        # 3. Map browser locale to our internal locale if needed
        # 4. Nothing matched: the default, which Babel would use anyway. Never None, templates print this
        #    (<html lang="None">, the language flag) and the price formatting reads it
        return _locale_aliases.get(browser_locale, browser_locale) or app.config['BABEL_DEFAULT_LOCALE']

    # Initialize Babel with locale selector
    # NOTE: uses the backported Flask-Babel plural fix; see
    # changedetectionio/flask_babel_backport.py.
    babel = BabelWithPluralBackport(app, locale_selector=get_locale)

    # Make i18n functions available to templates
    app.jinja_env.globals.update(
        _=gettext,
        get_locale=get_locale,
        get_flag_for_locale=get_flag_for_locale,
        available_languages=available_languages,
    )

    @app.context_processor
    def inject_llm_features_disabled():
        from changedetectionio.llm.evaluator import is_llm_features_disabled

        return dict(llm_features_disabled=is_llm_features_disabled())

    @app.context_processor
    def inject_sidebar_items():
        # Links plugins add to the left sidebar (register_sidebar_items hook), see sidebar-nav.html
        from changedetectionio.pluggy_interface import collect_sidebar_items

        return dict(plugin_sidebar_items=collect_sidebar_items(datastore))

    @app.context_processor
    def inject_notification_failed_count():
        # The red count on the menu's "Notifications" link. A number the queue handler keeps, no directory is read
        from changedetectionio import notification_delivery
        handler = notification_delivery.get_handler()
        return dict(notification_failed_count=handler.failed_count() if handler else 0)

    @app.context_processor
    def inject_has_visual_browser():
        # Whether any installed content fetcher can render the Add-Watch live preview -
        # sidebar-nav.html hides the Add-Watch link without one. Same capability lookup the
        # page's browser picker and /snapshot use, so they can't disagree.
        from changedetectionio.blueprint.add_watch_ui import browser_config

        return dict(has_visual_browser=browser_config.has_visual_browser(datastore))

    # Registered before check_authentication so rate limiting/filtering also covers /login and the API
    from changedetectionio.guard import guard_enabled
    if guard_enabled():
        from changedetectionio.guard import init_guard
        init_guard(app)

    # Set up a request hook to check authentication for all routes
    @app.before_request
    def check_authentication():
        has_password_enabled = datastore.data['settings']['application'].get(
            'password'
        ) or os.getenv("SALTED_PASS", False)

        # The list of logged in browsers for "Log out all sessions" (login_sessions.py): a page asked for by
        # one that is logged in. Not its static files, the API or the realtime connection.
        if has_password_enabled and flask_login.current_user.is_authenticated \
                and request.endpoint not in ('static_content', 'static_flags', 'skin_css', 'skin_asset') \
                and not request.path.startswith(('/api/', '/socket.io/')):
            from changedetectionio import login_sessions
            if not session.get(login_sessions.SESSION_KEY):
                session[login_sessions.SESSION_KEY] = login_sessions.new_id()
            login_sessions.seen(datastore.datastore_path, password_fingerprint(), session[login_sessions.SESSION_KEY],
                                request.user_agent.string)

        if has_password_enabled and not flask_login.current_user.is_authenticated:
            # Permitted
            if request.endpoint and request.endpoint == 'static_content' and request.view_args:
                # Handled by static_content handler
                return None
            # Permitted - the login page wears the skin too, and a skin is only colours, sizes and fonts
            elif request.endpoint in ('skin_css', 'skin_asset'):
                return None
            # Permitted - static flag icons need to load on login page
            elif request.endpoint and request.endpoint == 'static_flags':
                return None
            # Permitted - the PWA manifest carries no watch data, and bouncing it to /login
            # makes a password-protected instance silently un-installable: the browser gets
            # an HTML login page where it expected a manifest and drops the install option.
            # Permitted - the manifest and service worker carry no watch data, and bouncing
            # them to /login makes a password-protected instance silently un-installable: the
            # browser gets an HTML login page where it expected a manifest or JavaScript, the
            # registration fails, and with it the WebAPK the Android share target needs.
            elif request.endpoint in ('pwa.site_webmanifest', 'pwa.service_worker'):
                return None
            # Permitted - language selection should work on login page.
            # Both halves of the language modal must be exempt: it renders for anonymous
            # users (base.html deliberately leaves it outside the is_authenticated guard),
            # so exempting only set_language let you pick a language but bounced
            # "Auto-detect from browser" to /login without clearing the session locale.
            elif request.endpoint and request.endpoint in (
                'set_language',
                'ui.delete_locale_language_session_var_if_it_exists',
            ):
                return None
            # Permitted
            elif request.endpoint and 'login' in request.endpoint:
                return None
            elif request.endpoint in SHARED_DIFF_READ_ONLY_ENDPOINTS and datastore.data['settings'][
                'application'
            ].get('shared_diff_access'):
                return None
            elif request.method in flask_login.config.EXEMPT_METHODS:
                return None
            elif app.config.get('LOGIN_DISABLED'):
                return None
            # RSS access with token is allowed
            elif request.blueprint == 'rss':
                return None
            # Socket.IO routes - need separate handling
            elif request.path.startswith('/socket.io/'):
                return None
            # API routes - use their own auth mechanism (@auth.check_token)
            elif request.path.startswith('/api/'):
                return None
            # MCP server - its own access token (blueprint/mcp/__init__.py)
            elif request.blueprint == 'mcp':
                return None
            # MCP OAuth - discovery and the token endpoint are called by the assistant's server, not a browser with a
            # session; the authorize endpoint is the one that needs the login (blueprint/mcp/oauth)
            elif request.blueprint == 'mcp_oauth' and request.endpoint != 'mcp_oauth.authorize':
                return None
            else:
                return login_manager.unauthorized()

    # #4299: werkzeug's send_file() (via make_conditional) injects a Date
    # header into the WSGI response for conditional/static responses, and the
    # Werkzeug built-in server (allow_unsafe_werkzeug=True) then writes its own
    # Date via BaseHTTPRequestHandler.send_response() — emitting the Date
    # header line twice, which RFC 9110 forbids and nginx rejects ("upstream
    # sent duplicate header line"). Strip the application-side copy so the
    # server's single header is what reaches the wire.
    @app.after_request
    def strip_duplicate_date_header(response):
        if request.environ.get('SERVER_SOFTWARE', '').startswith('Werkzeug'):
            response.headers.pop("Date", None)
        return response

    # Dynamic/authenticated pages (forms carrying a CSRF token, watch data, settings) must not
    # be stored by an intermediate CDN or reverse proxy. Flask already sends "Vary: Cookie" on
    # these, but an edge cache configured to key purely on URL will ignore it and can serve a
    # stale CSRF token (breaking form submits) or one session's page to another visitor.
    # Only fills in the header when the route didn't set one, so the explicit Cache-Control on
    # static assets, screenshots, favicons and plugin files is left untouched. Note that
    # werkzeug's send_file() always sets Cache-Control, so file responses never reach here.
    @app.after_request
    def add_no_cache_headers(response):
        if 'Cache-Control' not in response.headers:
            response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        return response

    watch_api.add_resource(
        WatchHistoryDiff,
        '/api/v1/watch/<uuid_str:uuid>/difference/<string:from_timestamp>/<string:to_timestamp>',
        resource_class_kwargs={'datastore': datastore},
    )
    watch_api.add_resource(
        WatchSingleHistory,
        '/api/v1/watch/<uuid_str:uuid>/history/<string:timestamp>',
        resource_class_kwargs={'datastore': datastore, 'update_q': update_q},
    )
    watch_api.add_resource(
        WatchFavicon,
        '/api/v1/watch/<uuid_str:uuid>/favicon',
        resource_class_kwargs={'datastore': datastore},
    )
    watch_api.add_resource(
        WatchHistory,
        '/api/v1/watch/<uuid_str:uuid>/history',
        resource_class_kwargs={'datastore': datastore},
    )

    watch_api.add_resource(
        CreateWatch,
        '/api/v1/watch',
        resource_class_kwargs={'datastore': datastore, 'update_q': update_q},
    )

    watch_api.add_resource(
        Watch,
        '/api/v1/watch/<uuid_str:uuid>',
        resource_class_kwargs={'datastore': datastore, 'update_q': update_q},
    )

    watch_api.add_resource(
        SystemInfo,
        '/api/v1/systeminfo',
        resource_class_kwargs={'datastore': datastore, 'update_q': update_q, 'new_version_available': app.config['NEW_VERSION_AVAILABLE']},
    )

    watch_api.add_resource(Import, '/api/v1/import', resource_class_kwargs={'datastore': datastore})

    watch_api.add_resource(Tags, '/api/v1/tags', resource_class_kwargs={'datastore': datastore})

    watch_api.add_resource(
        Tag,
        '/api/v1/tag',
        '/api/v1/tag/<uuid_str:uuid>',
        resource_class_kwargs={'datastore': datastore, 'update_q': update_q},
    )

    watch_api.add_resource(Search, '/api/v1/search', resource_class_kwargs={'datastore': datastore})

    # For monitoring: what is waiting to be sent, and what failed
    watch_api.add_resource(NotificationQueueList, '/api/v1/notifications/queue', resource_class_kwargs={'datastore': datastore})
    watch_api.add_resource(NotificationFailedList, '/api/v1/notifications/failed', resource_class_kwargs={'datastore': datastore})

    watch_api.add_resource(Changes, '/api/v1/changes', resource_class_kwargs={'datastore': datastore})

    watch_api.add_resource(
        Notifications, '/api/v1/notifications', resource_class_kwargs={'datastore': datastore}
    )

    watch_api.add_resource(Spec, '/api/v1/full-spec')

    # processor_state_{name} providers for the watch API GET/list
    from changedetectionio.pluggy_interface import register_builtin_api_plugins
    register_builtin_api_plugins()

    # Processors' own plugin hooks and their built-in implementations (e.g. the restock charts)
    from changedetectionio.processors import register_processor_plugin_hooks
    register_processor_plugin_hooks()

    @login_manager.user_loader
    def user_loader(user_id):
        import hmac

        # Only a cookie issued for the password that is set right now is a login, see User.get_id()
        email, _, fingerprint = str(user_id).rpartition(USER_ID_FINGERPRINT_SEPARATOR)
        if not email and strtobool(os.getenv('KEEP_OLD_SESSIONS', 'no')):
            return load_user_from_cookie_without_fingerprint(user_id)

        if not email or not hmac.compare_digest(fingerprint, password_fingerprint()):
            return None

        user = User()
        user.id = email
        return user

    def load_user_from_cookie_without_fingerprint(user_id):
        """KEEP_OLD_SESSIONS: cookies issued before logins carried the password's fingerprint hold only the
        user id. Keep those logged in, but only while the password is still the one that was set when this
        installation was upgraded (recorded by update_35) - the first password change or removal ends them."""
        import hmac
        from changedetectionio.store.updates import password_marker

        application = datastore.data['settings']['application']
        marker_at_upgrade = application.get('password_marker_at_login_fingerprint_upgrade')
        current_password = os.getenv("SALTED_PASS") or application.get('password')
        if not marker_at_upgrade or not current_password:
            return None
        if not hmac.compare_digest(str(marker_at_upgrade), password_marker(current_password)):
            return None

        user = User()
        user.id = str(user_id)
        # Swap the browser over to cookies that carry the fingerprint
        session['_user_id'] = user.get_id()
        session['_remember'] = 'set'
        return user

    @login_manager.unauthorized_handler
    def unauthorized_handler():
        # Pass the current request path so users are redirected back after login.
        # full_path keeps the query string: a share arriving at /?pwa_preset_url=... on a
        # logged-out instance would otherwise come back from the login page as a bare "/",
        # silently dropping the URL the user just shared. full_path always appends "?", so
        # only use it when there was actually a query to preserve.
        target = request.full_path if request.query_string else request.path
        return redirect(url_for('login', redirect=target))

    @app.route('/logout', methods=['POST'])
    def logout():
        from changedetectionio import login_sessions
        session_id = session.pop(login_sessions.SESSION_KEY, None)
        if session_id:
            login_sessions.forget(datastore.datastore_path, password_fingerprint(), session_id)
        flask_login.logout_user()

        # Check if there's a redirect parameter to return to after re-login
        redirect_url = request.args.get('redirect')

        # If redirect is provided and safe, pass it to login page
        if redirect_url and is_safe_url(redirect_url):
            return redirect(url_for('login', redirect=redirect_url))

        # Otherwise just go to watchlist
        return redirect(url_for('watchlist.index'))

    @app.route('/set-language/<locale>', methods=['POST'])
    def set_language(locale):
        """Set the user's preferred language in the session"""
        if not request.cookies:
            logger.error("Cannot set language without session cookie")
            flash("Cannot set language without session cookie", 'error')
            return redirect(url_for('watchlist.index'))

        # Validate the locale against available languages
        if locale in language_codes:
            # Make session permanent so language preference persists across browser sessions
            # NOTE: This is the Flask session cookie (separate from Flask-Login's remember-me auth cookie)
            session.permanent = True
            session['locale'] = locale

            # CRITICAL: Flask-Babel caches the locale in the request context (ctx.babel_locale)
            # We must refresh to clear this cache so the new locale takes effect immediately
            # This is especially important for tests where multiple requests happen rapidly
            from flask_babel import refresh

            refresh()
        else:
            logger.error(f"Invalid locale {locale}, available: {language_codes}")

        # Check if there's a redirect parameter to return to the same page
        redirect_url = request.args.get('redirect')

        # If redirect is provided and safe, use it
        if redirect_url and is_safe_url(redirect_url):
            return redirect(redirect_url)

        # Otherwise redirect to watchlist
        return redirect(url_for('watchlist.index'))

    # https://github.com/pallets/flask/blob/93dd1709d05a1cf0e886df6223377bdab3b077fb/examples/tutorial/flaskr/__init__.py#L39
    # You can divide up the stuff like this
    @app.route('/login', methods=['GET', 'POST'])
    def login():
        # Extract and validate the redirect parameter
        redirect_url = request.args.get('redirect') or request.form.get('redirect')

        # Validate the redirect URL - default to watchlist if invalid
        if redirect_url and is_safe_url(redirect_url):
            validated_redirect = redirect_url
        else:
            validated_redirect = url_for('watchlist.index')

        if request.method == 'GET':
            if flask_login.current_user.is_authenticated:
                # Already logged in - redirect immediately to the target
                flash(gettext("Already logged in"))
                return redirect(validated_redirect)
            # 'notice' and not 'error': nothing has gone wrong yet, so it is a toast like every other message
            # (an error stays written in the page, see flask-toast-bridge.js)
            flash(gettext("You must be logged in, please log in."), 'notice')
            output = render_template("login.html", extra_title=f" - {gettext('Login')}", redirect_url=validated_redirect)
            return output

        user = User()
        user.id = "defaultuser@changedetection.io"

        password = request.form.get('password')

        # After a few wrong passwords the same address waits before the next try (login_throttle.py). Refused
        # before the password is looked at, so trying during the wait tells nothing about it.
        from changedetectionio import login_throttle
        throttle_key = login_throttle.client_key(request)
        wait = login_throttle.seconds_left(throttle_key)
        if wait:
            flash(gettext('Sorry, come back in at least %(seconds)s seconds', seconds=wait), 'error')
            return redirect(url_for('login', redirect=redirect_url if redirect_url else None))

        if user.check_password(password):
            login_throttle.forget(throttle_key)
            # A new login is a new line in the list of logged in browsers (login_sessions.py)
            session.pop('login_sid', None)
            flask_login.login_user(user, remember=True)
            # Redirect to the validated URL after successful login
            return redirect(validated_redirect)

        else:
            # Nothing typed is a slip of the hand, not a guess
            if password:
                login_throttle.record_failure(throttle_key)
            flash(gettext('Incorrect password'), 'error')

        return redirect(url_for('login', redirect=redirect_url if redirect_url else None))

    @app.before_request
    def before_request_handle_cookie_x_settings():
        # Set the auth cookie path if we're running as X-settings/X-Forwarded-Prefix
        if os.getenv('USE_X_SETTINGS') and 'X-Forwarded-Prefix' in request.headers:
            app.config['REMEMBER_COOKIE_PATH'] = request.headers['X-Forwarded-Prefix']
            app.config['SESSION_COOKIE_PATH'] = request.headers['X-Forwarded-Prefix']
        return None

    @app.route("/static/flags/<path:flag_path>", methods=['GET'])
    def static_flags(flag_path):
        """Handle flag icon files with subdirectories"""
        import re

        from flask import make_response

        # flag_path comes in as "1x1/de.svg" or "4x3/de.svg"
        if re.match(r'^(1x1|4x3)/[a-z0-9-]+\.svg$', flag_path.lower()):
            # Reconstruct the path safely with additional validation
            parts = flag_path.lower().split('/')
            if len(parts) != 2:
                abort(404)

            subdir = parts[0]
            svg_file = parts[1]

            # Extra validation: ensure subdir is exactly 1x1 or 4x3
            if subdir not in ['1x1', '4x3']:
                abort(404)

            # Extra validation: ensure svg_file only contains safe characters
            if not re.match(r'^[a-z0-9-]+\.svg$', svg_file):
                abort(404)

            try:
                response = make_response(send_from_directory(f"static/flags/{subdir}", svg_file))
                response.headers['Content-type'] = 'image/svg+xml'
                response.headers['Cache-Control'] = 'max-age=86400, public'  # Cache for 24 hours
                # Same for everyone, and the language modal pulls a few hundred of them - see
                # PublicStaticAssetSessionInterface for why the "Vary: Cookie" has to go.
                g.public_static_asset = True
                return response
            except FileNotFoundError:
                abort(404)
        else:
            abort(404)

    @app.route("/skin/<string:skin_id>/skin.css", methods=['GET'])
    def skin_css(skin_id):
        """The stylesheet of an installed skin, written by us from its checked YAML (see changedetectionio/skins)."""
        from flask import make_response

        from changedetectionio import skins

        etag = skins.skin_etag(skin_id)
        if not etag:
            abort(404)

        response = make_response()
        response.mimetype = 'text/css'
        response.set_etag(etag)
        response.headers['Cache-Control'] = 'no-cache'
        # The file's stat() answers a revalidation, the YAML is only read when the browser has no copy
        if etag in request.if_none_match:
            response.status_code = 304
            return response

        try:
            response.set_data(skins.skin_css(skins.load_skin(skin_id)))
        except skins.SkinError as e:
            logger.warning(f"Skin not served - {e}")
            abort(404)
        return response

    @app.route("/static/skinasset/<string:skin_id>/<string:filename>", methods=['GET'])
    def skin_asset(skin_id, filename):
        """A font, image or stylesheet that an installed skin declares. What may be asked for is decided in changedetectionio/skins."""
        from flask import make_response

        from changedetectionio import skins

        etag = skins.skin_asset_etag(skin_id, filename)
        if not etag:
            abort(404)
        if request.if_none_match.contains(etag):
            response = make_response('', 304)
        else:
            try:
                directory, name, mimetype = skins.skin_asset_path(skin_id, filename)
            except skins.SkinError as e:
                logger.warning(f"Skin file not served - {e}")
                abort(404)
            # Our own ETag below, not one more stat() for Flask's
            response = make_response(send_from_directory(directory, name, mimetype=mimetype, conditional=False))
            response.headers['X-Content-Type-Options'] = 'nosniff'
            # An SVG is a document: opened by its address it gets no script, no requests and not our origin
            response.headers['Content-Security-Policy'] = skins.ASSET_CSP
        response.set_etag(etag)
        response.headers['Cache-Control'] = 'no-cache'
        return response

    @app.route("/static/<string:group>/<string:filename>", methods=['GET'])
    def static_content(group, filename):
        import re

        from flask import make_response

        # Strict sanitization: only allow a-z, 0-9, and underscore (blocks .. and other traversal)
        group = re.sub(r'[^a-z0-9_-]+', '', group.lower())
        filename = filename

        # Additional safety: reject if sanitization resulted in empty strings
        if not group or not filename:
            abort(404)

        # The password can be kept in the settings or given in the environment, a watch's own files
        # (screenshot, favicon, selector data) need a login either way
        password_is_set = datastore.data['settings']['application'].get('password') or os.getenv("SALTED_PASS", False)

        if group == 'screenshot':
            # Could be sensitive, follow password requirements
            if (
                password_is_set
                and not flask_login.current_user.is_authenticated
            ):
                if not datastore.data['settings']['application'].get('shared_diff_access'):
                    abort(403)

            screenshot_filename = (
                "last-screenshot.png"
                if not request.args.get('error_screenshot')
                else "last-error-screenshot.png"
            )

            # `filename` is the UUID of the watch, and only a watch's own directory is read: put into a path as it
            # came, "." or ".." was a directory outside every watch, and on Windows a backslash or a drive letter
            # in it makes os.path.join() drop the datastore's path, \\host\share being a connection out to that
            # host (GHSA-c329-wwfv-mpx9)
            watch = datastore.data['watching'].get(filename)
            if not watch:
                abort(404)

            try:
                # set nocache, set content-type
                response = make_response(send_from_directory(watch.data_dir, screenshot_filename))
                response.headers['Content-type'] = 'image/png'
                response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
                response.headers['Pragma'] = 'no-cache'
                response.headers['Expires'] = 0
                return response

            except FileNotFoundError:
                abort(404)

        if group == 'favicon':
            # Could be sensitive, follow password requirements
            if (
                password_is_set
                and not flask_login.current_user.is_authenticated
            ):
                abort(403)
            # Get the watch object
            watch = datastore.data['watching'].get(filename)
            if not watch:
                abort(404)

            favicon_filename = watch.get_favicon_filename()
            if favicon_filename:
                # Use cached MIME type detection
                filepath = os.path.join(watch.data_dir, favicon_filename)

                mime = get_favicon_mime_type(filepath)
                if 'text' in mime:
                    logger.debug(
                        f"Aborting favicon request for {filename} because mimetype might be text (bad mimetype) '{mime}'"
                    )
                    abort(404)

                response = make_response(send_from_directory(watch.data_dir, favicon_filename))
                response.headers['Content-type'] = mime
                response.headers['Cache-Control'] = (
                    'max-age=300, must-revalidate'  # Cache for 5 minutes, then revalidate
                )
                from changedetectionio.favicon_utils import harden_favicon_response
                return harden_favicon_response(response)

        if group == 'visual_selector_data':
            # Could be sensitive, follow password requirements
            if (
                password_is_set
                and not flask_login.current_user.is_authenticated
            ):
                abort(403)

            # `filename` is the UUID of the watch, only a watch's own directory is read (GHSA-c329-wwfv-mpx9)
            watch = datastore.data['watching'].get(filename)
            if not watch:
                abort(404)

            try:
                # set nocache, set content-type,
                watch_directory = str(watch.data_dir)
                response = None
                if os.path.isfile(os.path.join(watch_directory, "elements.deflate")):
                    response = make_response(
                        send_from_directory(watch_directory, "elements.deflate")
                    )
                    response.headers['Content-Type'] = 'application/json'
                    response.headers['Content-Encoding'] = 'deflate'
                else:
                    logger.error(
                        f'Request elements.deflate at "{watch_directory}" but was not found.'
                    )
                    abort(404)

                if response:
                    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
                    response.headers['Pragma'] = 'no-cache'
                    response.headers['Expires'] = "0"

                return response

            except FileNotFoundError:
                abort(404)

        # Handle plugin group specially
        if group == 'plugin':
            # Serve files from plugin static directories
            import os as os_check

            from werkzeug.security import safe_join

            from changedetectionio.pluggy_interface import plugin_manager

            # Nobody has to be logged in for this one, so the name is settled before the filesystem is asked
            # about it: on Windows a backslash or a drive letter in it makes os.path.join() drop the plugin's
            # directory, and "is this a file" on \\host\share\x is then a connection out to that host
            # (GHSA-w586-hcjq-33q6)
            if any(c in filename for c in ('\\', ':', '\x00')):
                abort(404)

            for plugin_name, plugin_obj in plugin_manager.list_name_plugin():
                if hasattr(plugin_obj, 'plugin_static_path'):
                    try:
                        static_path = plugin_obj.plugin_static_path()
                        if static_path and os_check.path.isdir(static_path):
                            # Check if file exists in plugin's static directory, None when it would be outside it
                            plugin_file_path = safe_join(static_path, filename)
                            if plugin_file_path and os_check.path.isfile(plugin_file_path):
                                # Found the file in a plugin
                                response = make_response(send_from_directory(static_path, filename))
                                response.headers['Cache-Control'] = (
                                    'max-age=3600, public'  # Cache for 1 hour
                                )
                                return response
                    except Exception as e:
                        logger.debug(f"Error checking plugin {plugin_name} for static file: {e}")
                        pass

            # File not found in any plugin
            abort(404)

        # These files should be in our subdirectory
        try:
            response = make_response(send_from_directory(f"static/{group}", path=filename))
        except FileNotFoundError:
            abort(404)

        # SEND_FILE_MAX_AGE_DEFAULT=0 means werkzeug hands these out as "no-cache, max-age=0",
        # so every asset on every page load costs a request - a 304, but still a round trip.
        # A `?v=` matching the file's current fingerprint (added by _fingerprint_static_urls)
        # means the caller asked for this exact revision and can keep it for good; the next
        # upgrade changes the URL, not the cache entry. Anything unversioned - older cached
        # HTML, a hand-typed or third-party URL - keeps revalidating, where the ETag werkzeug
        # already set turns the round trip into a 304 rather than a re-download.
        if group in STATIC_CACHEABLE_GROUPS and request.args.get('v') == get_static_fingerprint(
            group, filename
        ):
            response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
            # werkzeug derived an "Expires: <now>" from SEND_FILE_MAX_AGE_DEFAULT=0. Cache-Control
            # wins over it for anything HTTP/1.1, but leaving the two contradicting each other
            # means an HTTP/1.0-era cache treats the file as already stale.
            response.expires = int(time.time()) + 31536000
        else:
            response.headers['Cache-Control'] = 'public, max-age=0, must-revalidate'

        # Identical for every visitor (the password-protected groups returned further up), so
        # let PublicStaticAssetSessionInterface strip the "Vary: Cookie" that would otherwise
        # key each of these on the caller's cookies and defeat the caching above.
        g.public_static_asset = True

        return response

    import changedetectionio.blueprint.browser_steps as browser_steps

    app.register_blueprint(
        browser_steps.construct_blueprint(datastore), url_prefix='/browser-steps'
    )

    from changedetectionio.blueprint.imports import (
        construct_blueprint as construct_import_blueprint,
    )

    app.register_blueprint(
        construct_import_blueprint(datastore, update_q, queuedWatchMetaData), url_prefix='/imports'
    )

    from changedetectionio.blueprint.add_watch_ui import (
        construct_blueprint as construct_add_watch_ui_blueprint,
    )

    app.register_blueprint(construct_add_watch_ui_blueprint(datastore), url_prefix='/add-watch-ui')

    import changedetectionio.blueprint.price_data_follower as price_data_follower

    app.register_blueprint(
        price_data_follower.construct_blueprint(datastore, update_q),
        url_prefix='/price_data_follower',
    )

    import changedetectionio.blueprint.tags as tags

    app.register_blueprint(tags.construct_blueprint(datastore), url_prefix='/tags')

    import changedetectionio.blueprint.check_proxies as check_proxies

    app.register_blueprint(
        check_proxies.construct_blueprint(datastore=datastore), url_prefix='/check_proxy'
    )

    import changedetectionio.blueprint.backups as backups

    app.register_blueprint(backups.construct_blueprint(datastore), url_prefix='/backups')

    import changedetectionio.blueprint.settings as settings

    app.register_blueprint(settings.construct_blueprint(datastore), url_prefix='/settings')

    import changedetectionio.conditions.blueprint as conditions

    app.register_blueprint(conditions.construct_blueprint(datastore), url_prefix='/conditions')

    import changedetectionio.blueprint.rss.blueprint as rss

    app.register_blueprint(rss.construct_blueprint(datastore), url_prefix='/rss')

    # watchlist UI buttons etc
    import changedetectionio.blueprint.ui as ui

    app.register_blueprint(
        ui.construct_blueprint(
            datastore, update_q, worker_pool, queuedWatchMetaData, watch_check_update
        )
    )

    # MCP server for AI assistants, JSON-RPC with its own access token, so no CSRF token.
    # Not registered at all with LLM_FEATURES_DISABLED or DISABLE_MCP=true.
    import changedetectionio.blueprint.mcp as mcp

    if not mcp.is_mcp_disabled():
        mcp_blueprint = mcp.construct_blueprint(datastore, update_q)
        csrf.exempt(mcp_blueprint)
        # /mcp/v1 versions our tool contract (names, arguments, results), not the MCP protocol, which is negotiated
        # per session. Additive changes stay in v1; only a breaking change would get a /mcp/v2.
        app.register_blueprint(mcp_blueprint, url_prefix='/mcp/v1')
        # OAuth sign-in for it (blueprint/mcp/oauth): /.well-known/oauth-* and /oauth/*, 404 unless offered. Only the
        # routes register here, nothing of Authlib loads until a sign-in happens
        import changedetectionio.blueprint.mcp.oauth as mcp_oauth
        app.register_blueprint(mcp_oauth.construct_blueprint(datastore))
        # Called by the assistant's server, not from a page with a form; /oauth/authorize keeps its CSRF token
        csrf.exempt('changedetectionio.blueprint.mcp.oauth.token')
        csrf.exempt('changedetectionio.blueprint.mcp.oauth.register')

    import changedetectionio.blueprint.pwa as pwa

    # url_prefix='' is required, not cosmetic - see the blueprint docstring
    app.register_blueprint(pwa.construct_blueprint(), url_prefix='')

    import changedetectionio.blueprint.watchlist as watchlist

    app.register_blueprint(
        watchlist.construct_blueprint(
            datastore=datastore, update_q=update_q, queuedWatchMetaData=queuedWatchMetaData
        ),
        url_prefix='',
    )

    # After the built-in blueprints, so a plugin can't take over a core blueprint name
    from changedetectionio.pluggy_interface import register_plugin_blueprints

    register_plugin_blueprints(app, datastore)

    # Initialize Socket.IO server conditionally based on settings
    socket_io_enabled = (
        datastore.data['settings']['application'].get('ui', {}).get('socket_io_enabled', True)
    )
    if socket_io_enabled and app.config.get('batch_mode'):
        socket_io_enabled = False
    if socket_io_enabled:
        from changedetectionio.realtime.socket_server import init_socketio

        global socketio_server
        socketio_server = init_socketio(app, datastore)
        logger.info("Socket.IO server initialized")
    else:
        logger.info("Socket.IO server disabled via settings")
        socketio_server = None

    # Memory cleanup endpoint
    @app.route('/gc-cleanup', methods=['GET'])
    @login_optionally_required
    def gc_cleanup():
        from flask import jsonify

        from changedetectionio.gc_cleanup import memory_cleanup

        result = memory_cleanup(app)
        return jsonify(
            {"status": "success", "message": "Memory cleanup completed", "result": result}
        )

    # Worker health check endpoint
    @app.route('/worker-health', methods=['GET'])
    @login_optionally_required
    def worker_health():
        from flask import jsonify

        expected_workers = int(
            os.getenv("FETCH_WORKERS", datastore.data['settings']['requests']['workers'])
        )

        # Get basic status
        status = worker_pool.get_worker_status()

        # Perform health check
        health_result = worker_pool.check_worker_health(
            expected_count=expected_workers,
            update_q=update_q,
            notification_q=notification_q,
            app=app,
            datastore=datastore,
        )

        return jsonify(
            {
                "status": "success",
                "worker_status": status,
                "health_check": health_result,
                "expected_workers": expected_workers,
            }
        )

    # Queue status endpoint
    @app.route('/queue-status', methods=['GET'])
    @login_optionally_required
    def queue_status():
        from flask import jsonify, request

        # Get specific UUID position if requested
        target_uuid = request.args.get('uuid')

        if target_uuid:
            position_info = update_q.get_uuid_position(target_uuid)
            return jsonify(
                {"status": "success", "uuid": target_uuid, "queue_position": position_info}
            )
        else:
            # Get pagination parameters
            limit = request.args.get('limit', type=int)
            offset = request.args.get('offset', type=int, default=0)
            summary_only = request.args.get('summary', type=bool, default=False)

            if summary_only:
                # Fast summary for large queues
                summary = update_q.get_queue_summary()
                return jsonify({"status": "success", "queue_summary": summary})
            else:
                # Get queued items with pagination support
                if limit is None:
                    # Default limit for large queues to prevent performance issues
                    queue_size = update_q.qsize()
                    if queue_size > 100:
                        limit = 50
                        logger.warning(
                            f"Large queue ({queue_size} items) detected, limiting to {limit} items. Use ?limit=N for more."
                        )

                all_queued = update_q.get_all_queued_uuids(limit=limit, offset=offset)
                return jsonify(
                    {"status": "success", "queue_size": update_q.qsize(), "queued_data": all_queued}
                )

    if strtobool(os.getenv('HISTORY_SNAPSHOT_FILE_ALLOW_OUTSIDE_WATCH_DATADIR', 'False')):
        logger.warning(
            "SECURITY WARNING: HISTORY_SNAPSHOT_FILE_ALLOW_OUTSIDE_WATCH_DATADIR is enabled — "
            "snapshot reads are NOT confined to the watch data directory. "
            "This disables protection against path traversal via restored backups (GHSA-8757-69j2-hx56)."
        )

    # Memory/CPU management -
    # Freeze the startup object graph into the "permanent generation" so that the cyclic
    # garbage collector never traverses it again, this allows more of the app to swap into 'cold' RAM
    if (
        'pytest' not in sys.modules
        and 'PYTEST_CURRENT_TEST' not in os.environ
        and not strtobool(os.getenv('DISABLE_GC_FREEZE', 'no'))
    ):
        gc.collect()
        gc.freeze()
        logger.debug(
            f"GC: froze {gc.get_freeze_count()} startup objects into the permanent generation"
        )

    # Start the async workers during app initialization
    # Can be overridden by ENV or use the default settings
    n_workers = int(os.getenv("FETCH_WORKERS", datastore.data['settings']['requests']['workers']))
    logger.info(f"Starting {n_workers} workers during app initialization")
    worker_pool.start_workers(n_workers, update_q, notification_q, app, datastore)

    # Deleting a watch that is being checked stops that check, the worker is replaced
    def stop_check_of_deleted_watch(sender=None, watch_uuid=None, **kwargs):
        if watch_uuid and worker_pool.is_watch_running(watch_uuid):
            worker_pool.cancel_running_uuid(watch_uuid, update_q=update_q, notification_q=notification_q,
                                            app=app, datastore=datastore)

    signal('watch_deleted').connect(stop_check_of_deleted_watch, weak=False)

    # Skip background threads in batch mode (just process queue and exit)
    batch_mode = app.config.get('batch_mode', False)
    if not batch_mode:
        # @todo handle ctrl break
        # Supervised: if the ticker ever returns or raises it is logged CRITICAL and
        # restarted. A bare Thread cannot be restarted once its target returns, and a
        # dead ticker means no watch is ever checked again while the process keeps
        # looking healthy. Note this keeps a real Thread handle - Thread(...).start()
        # returns None, so the old assignment left `ticker_thread` permanently None.
        ticker_thread = start_supervised_thread(
            target=ticker_thread_check_time_launch_checks,
            name="TickerThread-ScheduleChecker",
            exit_event=app.config.exit,
            # sigshutdown_handler() sets both of these; check both so a restart
            # can never race an in-progress shutdown.
            is_shutting_down=lambda: bool(getattr(datastore, 'stop_thread', False)),
        )

        # What the notification queue handler kept from the last run is picked up before anything is sent
        notification_delivery.get_handler().start()

        # Start configurable number of notification workers (default 1)
        notification_workers = int(os.getenv("NOTIFICATION_WORKERS", "1"))
        for i in range(notification_workers):
            threading.Thread(
                target=notification_runner, args=(i,), daemon=True, name=f"NotificationRunner-{i}"
            ).start()
        logger.info(f"Started {notification_workers} notification worker(s)")

        in_pytest = "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ
        # Check for new release version, but not when running in test/build or pytest
        if (
            not os.getenv("GITHUB_REF", False)
            and not strtobool(os.getenv('DISABLE_VERSION_CHECK', 'no'))
            and not in_pytest
        ):
            threading.Thread(
                target=check_for_new_version, daemon=True, name="VersionChecker"
            ).start()
    else:
        logger.info("Batch mode: Skipping ticker thread, notification runner, and version checker")

    # Return the Flask app - the Socket.IO will be attached to it but initialized separately
    # This avoids circular dependencies
    return app


# Check for new version and anonymous stats
def check_for_new_version():
    import requests
    import urllib3

    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    session = requests.Session()
    session.verify = False

    while not app.config.exit.is_set():
        try:
            r = session.post(
                "https://changedetection.io/check-ver.php",
                data={
                    'version': __version__,
                    'app_guid': datastore.data['app_guid'],
                    'watch_count': len(datastore.data['watching']),
                },
            )
        except:
            pass

        try:
            if "new_version" in r.text:
                app.config['NEW_VERSION_AVAILABLE'] = True
        except:
            pass

        # Check daily
        app.config.exit.wait(86400)


def notification_runner(worker_id=0):
    with app.app_context():
        while not app.config.exit.is_set():
            from changedetectionio import notification_delivery
            queue_handler = notification_delivery.get_handler()
            # "Pause all sending" on the notification activity page: everything waits where it is, but for the
            # ones that were let out one by one ("Send now")
            released = None
            if queue_handler and queue_handler.is_paused():
                released = queue_handler.pop_released()
                if released is None:
                    app.config.exit.wait(1)
                    continue
            try:
                # Multiple workers can run concurrently (configurable via NOTIFICATION_WORKERS)
                queued_item = released if released is not None else notification_q.get(block=False)
            except queue.Empty:
                # Whatever is due for another attempt goes back on the queue
                if queue_handler:
                    try:
                        queue_handler.requeue_due()
                    except Exception as e:
                        logger.error(f"Notification worker {worker_id} - looking for notifications due again: {e}")
                app.config.exit.wait(1)

            else:
                # What is on the queue is the notification itself, or where the queue handler keeps it
                try:
                    n_object = queue_handler.load(queued_item) if queue_handler else queued_item
                except Exception as e:
                    logger.error(f"Notification worker {worker_id} - could not load a queued notification: {e}")
                    n_object = None
                if n_object is None:
                    continue

                sent_obj = None
                send_error = None

                try:
                    from changedetectionio.notification.handler import process_notification

                    # Fallback to system config if not set
                    if not n_object.get('notification_body') and datastore.data['settings'][
                        'application'
                    ].get('notification_body'):
                        n_object['notification_body'] = datastore.data['settings'][
                            'application'
                        ].get('notification_body')

                    if not n_object.get('notification_title') and datastore.data['settings'][
                        'application'
                    ].get('notification_title'):
                        n_object['notification_title'] = datastore.data['settings'][
                            'application'
                        ].get('notification_title')

                    if not n_object.get('notification_format') and datastore.data['settings'][
                        'application'
                    ].get('notification_format'):
                        n_object['notification_format'] = datastore.data['settings'][
                            'application'
                        ].get('notification_format')
                    if n_object.get('notification_urls', {}):
                        sent_obj = process_notification(n_object, datastore)

                except Exception as e:
                    send_error = e
                    logger.error(
                        f"Notification worker {worker_id} - Watch URL: {n_object['watch_url']}  Error {str(e)}"
                    )

                    # UUID wont be present when we submit a 'test' from the global settings
                    if 'uuid' in n_object:
                        datastore.update_watch(
                            uuid=n_object['uuid'],
                            update_obj={
                                'last_notification_error': "Notification error detected, see the notification activity."
                            },
                        )

                    with app.app_context():
                        app.config['watch_check_update_SIGNAL'].send(
                            app_context=app, watch_uuid=n_object.get('uuid')
                        )

                # Tell the queue handler how it went: sent, or to be tried again / kept as failed
                if queue_handler:
                    try:
                        if send_error is None:
                            queue_handler.sent(queued_item, sent_obj)
                        else:
                            queue_handler.failed(queued_item, send_error)
                    except Exception as e:
                        logger.error(f"Notification worker {worker_id} - recording the result of a notification: {e}")


# Threaded runner, look for new watches to feed into the Queue.
def ticker_thread_check_time_launch_checks():
    import random
    from changedetectionio.pluggy_interface import apply_recheck_seconds_override

    proxy_last_called_time = {}
    last_health_check = 0

    recheck_time_minimum_seconds = int(os.getenv('MINIMUM_SECONDS_RECHECK_TIME', 3))
    logger.debug(f"System env MINIMUM_SECONDS_RECHECK_TIME {recheck_time_minimum_seconds}")

    # Workers are now started during app initialization, not here
    WAIT_TIME_BETWEEN_LOOP = 1.0 if not IN_PYTEST else 0.01
    if IN_PYTEST:
        # The time between loops should be less than the first .sleep/wait in def wait_for_all_checks() of tests/util.py
        logger.warning(
            f"Looks like we're in PYTEST! Setting time between searching for items to add to the queue to {WAIT_TIME_BETWEEN_LOOP}s"
        )

    while not app.config.exit.is_set():
        # Periodic worker health check (every 60 seconds)
        now = time.time()
        if now - last_health_check > 60:
            expected_workers = int(
                os.getenv("FETCH_WORKERS", datastore.data['settings']['requests']['workers'])
            )
            health_result = worker_pool.check_worker_health(
                expected_count=expected_workers,
                update_q=update_q,
                notification_q=notification_q,
                app=app,
                datastore=datastore,
            )

            if health_result['status'] != 'healthy':
                logger.warning(f"Worker health check: {health_result['message']}")

            last_health_check = now

        # Get a list of watches by UUID that are currently fetching data
        running_uuids = worker_pool.get_running_uuids()

        # Build set of queued UUIDs once for O(1) lookup instead of O(n) per watch
        queued_uuids = {q_item.item['uuid'] for q_item in update_q.queue}

        # Re #232 - Deepcopy the data incase it changes while we're iterating through it all
        watch_uuid_list = []
        while True:
            try:
                # Get a list of watches sorted by last_checked, [1] because it gets passed a tuple
                # This is so we examine the most over-due first
                for k in sorted(
                    datastore.data['watching'].items(),
                    key=lambda item: item[1].get('last_checked', 0),
                ):
                    watch_uuid_list.append(k[0])

            except RuntimeError:
                # RuntimeError: dictionary changed size during iteration
                time.sleep(0.1)
                watch_uuid_list = []
            else:
                break

        recheck_time_system_seconds = int(datastore.threshold_seconds)
        # Usually empty. Worked out once per pass, not per watch, see model/group_settings.py
        recheck_time_groups = groups_with_recheck_time(datastore)

        # Check for watches outside of the time threshold to put in the thread queue.
        for watch_index, uuid in enumerate(watch_uuid_list):
            # Re #438 - Check queue size every 100 watches for CPU efficiency (not every watch)
            if watch_index % 100 == 0:
                current_queue_size = update_q.qsize()
                if current_queue_size >= MAX_QUEUE_SIZE:
                    logger.debug(
                        f"Queue size limit reached ({current_queue_size}/{MAX_QUEUE_SIZE}), stopping scheduler this iteration."
                    )
                    break

            # Check if all checks are paused - this loop could get stuck on very long lists of watches, best to check here.
            if datastore.data['settings']['application'].get('all_paused', False):
                app.config.exit.wait(1)
                break

            now = time.time()
            watch = datastore.data['watching'].get(uuid)
            if not watch:
                logger.error(f"Watch: {uuid} no longer present.")
                continue

            # No need todo further processing if it's paused
            if watch['paused']:
                continue

            # A group that is switched on for recheck time decides both the interval and the schedule
            group_recheck_time = (
                recheck_time_group_choice(watch, recheck_time_groups) if recheck_time_groups else None
            )

            # @todo - Maybe make this a hook?
            # Time schedule limit - Decide between group, watch or global settings
            scheduler_source = None
            if group_recheck_time:
                time_schedule_limit = group_time_schedule_limit(group_recheck_time.group)
                scheduler_source = f"group '{group_recheck_time.group.get('title')}'"

            elif watch.get('time_between_check_use_default'):
                time_schedule_limit = datastore.data['settings']['requests'].get(
                    'time_schedule_limit', {}
                )
                scheduler_source = 'system/global settings'

            else:
                time_schedule_limit = watch.get('time_schedule_limit')
                scheduler_source = 'watch'

            tz_name = default_timezone_name(
                datastore.data['settings']['application'].get('scheduler_timezone_default')
            )

            if time_schedule_limit and time_schedule_limit.get('enabled'):
                logger.trace(
                    f"{uuid} Time scheduler - Using scheduler settings from {scheduler_source}"
                )
                try:
                    result = is_within_schedule(
                        time_schedule_limit=time_schedule_limit, default_tz=tz_name
                    )
                    if not result:
                        logger.trace(f"{uuid} Time scheduler - not within schedule skipping.")
                        continue
                except Exception as e:
                    # `continue`, never `return` — this runs inside the ticker thread's
                    # main `while not exit.is_set()` loop, so returning here killed the
                    # scheduler outright and no watch was ever checked again until
                    # restart. One watch with a bad schedule must not stop the others.
                    logger.error(
                        f"{uuid} - Recheck scheduler, error handling timezone, check skipped - TZ name '{tz_name}' - {str(e)}"
                    )
                    continue

            # If they supplied an individual entry minutes to threshold.
            # A watch that opted out of the defaults but has no interval of its own (all None/0, e.g. from
            # an import, restore or hand-edited watch.json) must fall back to the system default,
            # otherwise threshold is 0 and it is rechecked on every scheduler pass.
            if group_recheck_time:
                # A group with only a time schedule leaves the interval to the system default
                threshold = group_recheck_time.value or recheck_time_system_seconds
            else:
                threshold = (
                    recheck_time_system_seconds
                    if watch.get('time_between_check_use_default')
                    else watch.threshold_seconds() or recheck_time_system_seconds
                )
            # A plugin that has the watch under its control has the last word
            threshold = apply_recheck_seconds_override(watch, datastore, threshold)

            # #580 - Jitter plus/minus amount of time to make the check seem more random to the server
            jitter = datastore.data['settings']['requests'].get('jitter_seconds', 0)
            if jitter > 0:
                if watch.jitter_seconds == 0:
                    watch.jitter_seconds = random.uniform(-abs(jitter), jitter)

            seconds_since_last_recheck = now - watch['last_checked']

            if (
                seconds_since_last_recheck >= (threshold + watch.jitter_seconds)
                and seconds_since_last_recheck >= recheck_time_minimum_seconds
            ):
                if uuid not in running_uuids and uuid not in queued_uuids:
                    # Proxies can be set to have a limit on seconds between which they can be called
                    watch_proxy = datastore.get_preferred_proxy_for_watch(uuid=uuid)
                    if watch_proxy and watch_proxy in list(datastore.proxy_list.keys()):
                        # Proxy may also have some threshold minimum
                        proxy_list_reuse_time_minimum = int(
                            datastore.proxy_list.get(watch_proxy, {}).get('reuse_time_minimum', 0)
                        )
                        if proxy_list_reuse_time_minimum:
                            proxy_last_used_time = proxy_last_called_time.get(watch_proxy, 0)
                            time_since_proxy_used = int(time.time() - proxy_last_used_time)
                            if time_since_proxy_used < proxy_list_reuse_time_minimum:
                                # Not enough time difference reached, skip this watch
                                logger.debug(
                                    f"> Skipped UUID {uuid} "
                                    f"using proxy '{watch_proxy}', not "
                                    f"enough time between proxy requests "
                                    f"{time_since_proxy_used}s/{proxy_list_reuse_time_minimum}s"
                                )
                                continue
                            else:
                                # Record the last used time
                                proxy_last_called_time[watch_proxy] = int(time.time())

                    # running_uuids / queued_uuids are from the start of this pass: a worker may have taken it since
                    if worker_pool.is_watch_running(uuid) or uuid in update_q.get_queued_uuids():
                        continue

                    # Use Epoch time as priority, so we get a "sorted" PriorityQueue, but we can still push a priority 1 into it.
                    priority = int(time.time())

                    # Into the queue with you. scheduled_at lets a worker drop it when the watch was checked since
                    # (a worker between taking it off the queue and claiming it is in neither list above)
                    queued_successfully = worker_pool.queue_item_async_safe(
                        update_q,
                        queuedWatchMetaData.PrioritizedItem(priority=priority, item={'uuid': uuid, 'scheduled_at': now}),
                    )
                    if queued_successfully:
                        logger.debug(
                            f"> Queued watch UUID {uuid} "
                            f"Checked at {watch['last_checked']} "
                            f"queued at {now:0.2f} priority {priority} "
                            f"jitter {watch.jitter_seconds:0.2f}s, "
                            f"{now - watch['last_checked']:0.2f}s since Checked"
                        )
                    else:
                        logger.critical(
                            f"CRITICAL: Failed to queue watch UUID {uuid} in ticker thread!"
                        )

                    # Reset for next time
                    watch.jitter_seconds = 0

        # Should be low so we can break this out in testing
        app.config.exit.wait(WAIT_TIME_BETWEEN_LOOP)

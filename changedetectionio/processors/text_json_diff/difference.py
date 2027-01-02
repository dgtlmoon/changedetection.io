"""
History/diff rendering for text_json_diff processor.

This module handles the visualization of text/HTML/JSON changes by rendering
a side-by-side or unified diff view with syntax highlighting and change markers.
"""

import os
import time
from flask_babel import gettext
from loguru import logger

from changedetectionio import diff, strtobool
from changedetectionio.diff import (
    REMOVED_PLACEMARKER_OPEN, ADDED_PLACEMARKER_OPEN, CHANGED_PLACEMARKER_OPEN, CHANGED_INTO_PLACEMARKER_OPEN
)
from changedetectionio.notification.handler import apply_html_color_to_body


def build_diff_cell_visualizer(content, resolution=100):
    """
    Build a visual cell grid for the diff visualizer.

    Analyzes the content for placemarkers indicating changes and creates a
    grid of cells representing the document, with each cell marked as:
    - 'deletion' for removed content
    - 'insertion' for added content
    - 'mixed' for cells containing both deletions and insertions
    - empty string for cells with no changes

    Args:
        content: The diff content with placemarkers
        resolution: Number of cells to create (default 100)

    Returns:
        List of dicts with 'class' key for each cell's CSS class
    """
    if not content:
        return [{'class': ''} for _ in range(resolution)]
    now = time.time()
    # Work with character positions for better accuracy
    content_length = len(content)

    if content_length == 0:
        return [{'class': ''} for _ in range(resolution)]

    chars_per_cell = max(1, content_length / resolution)

    # Track change type for each cell
    cell_data = {}

    # Placemarkers to detect
    change_markers = {
        REMOVED_PLACEMARKER_OPEN: 'deletion',
        ADDED_PLACEMARKER_OPEN: 'insertion',
        CHANGED_PLACEMARKER_OPEN: 'deletion',
        CHANGED_INTO_PLACEMARKER_OPEN: 'insertion',
    }

    # Find all occurrences of each marker
    for marker, change_type in change_markers.items():
        pos = 0
        while True:
            pos = content.find(marker, pos)
            if pos == -1:
                break

            # Calculate which cell this marker falls into
            cell_index = min(int(pos / chars_per_cell), resolution - 1)

            if cell_index not in cell_data:
                cell_data[cell_index] = change_type
            elif cell_data[cell_index] != change_type:
                # Mixed changes in this cell
                cell_data[cell_index] = 'mixed'

            pos += len(marker)

    # Build the cell list
    cells = []
    for i in range(resolution):
        change_type = cell_data.get(i, '')
        cells.append({'class': change_type})

    logger.debug(f"Built diff cell visualizer: {len([c for c in cells if c['class']])} cells with changes out of {resolution} in {time.time() - now:.2f}s")

    return cells

# Diff display preferences configuration - single source of truth
DIFF_PREFERENCES_CONFIG = {
    'changesOnly': {'default': True, 'type': 'bool'},
    'ignoreWhitespace': {'default': False, 'type': 'bool'},
    'removed': {'default': True, 'type': 'bool'},
    'added': {'default': True, 'type': 'bool'},
    'replaced': {'default': True, 'type': 'bool'},
    'type': {'default': 'diffLines', 'type': 'value', 'allowed': ('diffLines', 'diffWords')},
    # persist=False: the style filters above are remembered per watch (see below), but this
    # one asks the LLM for a wider summary, and a remembered tick would spend tokens on every
    # new change pair without the operator asking again. It resets on each visit.
    'llm_all_changes': {'default': False, 'type': 'bool', 'persist': False},
}

# Where a watch's last submitted display preferences are kept: watch['ui_prefs']['diff_display'].
# Stored on the watch itself (not in a cookie) so the setting follows the watch rather than the
# browser it was set in. UI-only settings share the one 'ui_prefs' key rather than each adding a
# top-level key, since every extra key on every watch costs memory. 'ui_prefs' is listed in
# SYSTEM_MANAGED_NON_SPEC_FIELDS so writing it does not flag the watch as edited - an edited
# watch skips the unchanged-content shortcut on its next check, and merely looking at a diff
# must not cost a reprocess. 'ui_prefs' is also in model.frozen.INTERNED_WATCH_KEYS, so watches
# that saved the same filters share one read-only copy - never modify it in place.
UI_PREFERENCES_WATCH_KEY = 'ui_prefs'
DIFF_PREFERENCES_UI_KEY = 'diff_display'


def _watch_ui_preferences(watch):
    ui_prefs = watch.get(UI_PREFERENCES_WATCH_KEY)
    return ui_prefs if isinstance(ui_prefs, dict) else {}


def read_saved_diff_preferences(watch):
    """Preferences saved from the last submission on this watch's history page.

    Saved values are only accepted when they match the shape their config entry declares -
    a real bool for bool keys, a known diff type for 'type'. Anything else (missing, wrong
    type, hand-edited watch.json, a key we no longer use) is dropped so that key falls back
    to its default, and a malformed value can never break the page.
    """
    saved = _watch_ui_preferences(watch).get(DIFF_PREFERENCES_UI_KEY)
    if not isinstance(saved, dict):
        return {}

    prefs = {}
    for key, config in DIFF_PREFERENCES_CONFIG.items():
        if key not in saved or not config.get('persist', True):
            continue
        value = saved[key]
        if config['type'] == 'bool':
            if isinstance(value, bool):
                prefs[key] = value
        elif value in config.get('allowed', ()):
            prefs[key] = value

    return prefs


def request_may_save_diff_preferences(datastore):
    """Whether this request is allowed to change what the watch remembers.

    `shared_diff_access` exempts this page from login so a history link can be handed to
    someone without an account, and auth_decorator.SHARED_DIFF_READ_ONLY_ENDPOINTS classes
    it read-only - the advisory that introduced that set (GHSA-vwgh-2hvh-4xm5) was exactly
    a state-changing endpoint reached through the exemption. So an anonymous viewer's
    filters still apply to the page they asked for; they are simply not written to the
    watch, where they would decide what the operator sees on their next visit and would
    commit the watch to disk once per request.

    Where that exemption cannot apply, the route is unreachable while logged out, so the
    visitor is the operator.
    """
    from flask import current_app
    from flask_login import current_user

    application_settings = datastore.data['settings']['application']
    if not (application_settings.get('password') or os.getenv("SALTED_PASS", False)):
        return True
    if current_app.config.get('LOGIN_DISABLED'):
        return True
    if not application_settings.get('shared_diff_access'):
        return True

    return bool(current_user.is_authenticated)


def render(watch, datastore, request, url_for, render_template, flash, redirect, extract_form=None):
    """
    Render the history/diff view for text/JSON/HTML changes.

    Args:
        watch: The watch object
        datastore: The ChangeDetectionStore instance
        request: Flask request object
        url_for: Flask url_for function
        render_template: Flask render_template function
        flash: Flask flash function
        redirect: Flask redirect function
        extract_form: Optional pre-built extract form (for error cases)

    Returns:
        Rendered HTML response
    """
    from changedetectionio import forms

    uuid = watch.get('uuid')

    extra_stylesheets = [url_for('static_content', group='styles', filename='diff.css')]

    # Use provided form or create a new one
    if extract_form is None:
        extract_form = forms.extractDataForm(formdata=request.form,
                                             data={'extract_regex': request.form.get('extract_regex', '')}
                                             )
    # Resolve which two snapshots we're comparing (shared with all processors' diff pages).
    from changedetectionio.processors.difference_base import resolve_diff_versions
    diff_versions = resolve_diff_versions(watch, request)
    dates = diff_versions.dates
    from_version = diff_versions.from_version
    to_version = diff_versions.to_version
    from_version_file_contents = diff_versions.from_contents
    to_version_file_contents = diff_versions.to_contents

    screenshot_url = watch.get_screenshot()

    is_html_webdriver = watch.fetcher_supports_screenshots

    password_enabled_and_share_is_off = False
    if datastore.data['settings']['application'].get('password') or os.getenv("SALTED_PASS", False):
        password_enabled_and_share_is_off = not datastore.data['settings']['application'].get('shared_diff_access')

    from changedetectionio.pluggy_interface import set_watch_last_viewed
    set_watch_last_viewed(datastore, uuid, time.time(), source='history')

    # Parse diff preferences from request using config as single source of truth
    # Check if this is a user submission (any diff pref param exists in query string)
    user_submitted = any(key in request.args for key in DIFF_PREFERENCES_CONFIG.keys())

    # A fresh load restores what this watch was last viewed with, not the config defaults
    saved_prefs = {} if user_submitted else read_saved_diff_preferences(watch)

    diff_prefs = {}
    for key, config in DIFF_PREFERENCES_CONFIG.items():
        if user_submitted:
            # User submitted form - missing checkboxes are explicitly OFF
            if config['type'] == 'bool':
                diff_prefs[key] = strtobool(request.args.get(key, 'off'))
            else:
                diff_prefs[key] = request.args.get(key, config['default'])
        else:
            # Initial load - this watch's saved preferences, else defaults from config
            diff_prefs[key] = saved_prefs.get(key, config['default'])

    # Remember the submission so the next visit to this watch - in any browser, on any
    # device - renders the same view. Only write when something actually changed, or every
    # click on a filter would commit the watch to disk again, and only for a requester who
    # is entitled to change it (see request_may_save_diff_preferences).
    if user_submitted and request_may_save_diff_preferences(datastore):
        prefs_to_save = {key: value for key, value in diff_prefs.items()
                         if DIFF_PREFERENCES_CONFIG[key].get('persist', True)}
        ui_prefs = _watch_ui_preferences(watch)
        if ui_prefs.get(DIFF_PREFERENCES_UI_KEY) != prefs_to_save:
            # Assign a new dict - the stored one is a shared read-only copy (see
            # model/frozen.py) - keeping any other UI preferences alongside.
            watch.update({UI_PREFERENCES_WATCH_KEY: {**ui_prefs, DIFF_PREFERENCES_UI_KEY: prefs_to_save}})
            watch.commit()

    content = diff.render_diff(previous_version_file_contents=from_version_file_contents,
                               newest_version_file_contents=to_version_file_contents,
                               include_replaced=diff_prefs['replaced'],
                               include_added=diff_prefs['added'],
                               include_removed=diff_prefs['removed'],
                               include_equal=diff_prefs['changesOnly'],
                               ignore_junk=diff_prefs['ignoreWhitespace'],
                               word_diff=diff_prefs['type'] == 'diffWords',
                               )

    # Build cell grid visualizer before applying HTML color (so we can detect placemarkers)
    diff_cell_grid = build_diff_cell_visualizer(content)

    content = apply_html_color_to_body(n_body=content)
    offscreen_content = render_template("diff-offscreen-options.html")

    note = diff_versions.note

    llm_configured = bool(
        datastore.data.get('settings', {}).get('application', {}).get('llm', {}).get('model')
    )

    # Load cached AI diff summary for this exact from→to + prompt combination
    viewing_latest = diff_versions.viewing_latest
    llm_diff_summary = ''
    llm_summary_prompt = ''
    if llm_configured:
        try:
            from changedetectionio.llm.evaluator import (
                get_effective_summary_prompt, build_summary_cache_prompt,
            )
            _prompt = get_effective_summary_prompt(watch, datastore)
            llm_summary_prompt = _prompt
            # Must match the cache_prompt the worker writes and the UI ajax route reads —
            # using UI default diff prefs so the initial render finds the worker's pre-cache.
            from changedetectionio.llm.evaluator import get_llm_settings
            _ls = get_llm_settings(datastore)
            _max_summary_tokens = _ls.max_summary_tokens
            _llm_model = _ls.model
            _cache_prompt = build_summary_cache_prompt(
                effective_prompt=_prompt,
                max_summary_tokens=_max_summary_tokens,
                model=_llm_model,
            )
            llm_diff_summary = watch.get_llm_diff_summary(from_version, to_version, prompt=_cache_prompt)
        except Exception as e:
            logger.warning(f"Could not load llm-diff-summary for {uuid}: {e}")

    from changedetectionio.pluggy_interface import collect_watch_history_tabs
    output = render_template("diff.html",
                             #initial_scroll_line_number=100,
                             bottom_horizontal_offscreen_contents=offscreen_content,
                             content=content,
                             current_diff_label=watch.label,
                             current_diff_url=watch.open_link,
                             diff_cell_grid=diff_cell_grid,
                             diff_prefs=diff_prefs,
                             extra_classes=' '.join(filter(None, ['difference-page', 'llm-configured' if llm_configured else ''])),
                             extra_stylesheets=extra_stylesheets,
                             extra_tabs=collect_watch_history_tabs(watch, datastore, page='difference'),
                             extra_title=f" - {watch.label} - {gettext('History')}",
                             extract_form=extract_form,
                             from_version=str(from_version),
                             is_html_webdriver=is_html_webdriver,
                             last_error=watch['last_error'],
                             last_error_screenshot=watch.get_error_snapshot(),
                             last_error_text=watch.get_error_text(),
                             newest=to_version_file_contents,
                             newest_version_timestamp=dates[-1],
                             note=note,
                             password_enabled_and_share_is_off=password_enabled_and_share_is_off,
                             pure_menu_fixed=False,
                             screenshot=screenshot_url,
                             to_version=str(to_version),
                             uuid=uuid,
                             versions=dates,  # All except current/last
                             watch=watch,
                             watch_a=watch,
                             llm_configured=llm_configured,
                             llm_diff_summary=llm_diff_summary,
                             llm_summary_prompt=llm_summary_prompt,
                             viewing_latest=viewing_latest,
                             )
    return output

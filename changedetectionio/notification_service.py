#!/usr/bin/env python3

"""
Notification Service Module
Extracted from update_worker.py to provide standalone notification functionality
for both sync and async workers
"""
import datetime
import re

import pytz
from loguru import logger
import time

from changedetectionio.notification import default_notification_format, valid_notification_formats


def _group_notification_mode(tag):
    """How this group's notification settings are used, see GROUP_NOTIFICATION_MODE_* - anything unknown or
    unset is 'off', the group's notification settings are not used. (Groups saved before 'off' existed were given
    their mode by the datastore update, see group_notification_mode_for_older_data())"""
    from changedetectionio.notification import (
        GROUP_NOTIFICATION_MODE_ADD,
        GROUP_NOTIFICATION_MODE_FALLBACK,
        GROUP_NOTIFICATION_MODE_OFF,
        GROUP_NOTIFICATION_MODE_REPLACE,
    )
    mode = tag.get('notification_group_mode')
    if mode in (GROUP_NOTIFICATION_MODE_FALLBACK, GROUP_NOTIFICATION_MODE_ADD, GROUP_NOTIFICATION_MODE_REPLACE):
        return mode
    return GROUP_NOTIFICATION_MODE_OFF


def _check_cascading_vars(datastore, var_name, watch, system_fallback=True):
    """
    Check notification variables in cascading priority:
    Individual watch settings > Tag settings > Global settings

    Groups that send their notification on their own (see notification_senders()) are not
    part of this lookup. system_fallback=False stops before the global settings.
    """
    from changedetectionio.notification import (
        GROUP_NOTIFICATION_MODE_FALLBACK,
        USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH,
        default_notification_body,
        default_notification_title
    )

    # Would be better if this was some kind of Object where Watch can reference the parent datastore etc
    v = watch.get(var_name)
    if v and not watch.get('notification_muted'):
        if var_name == 'notification_format' and v == USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH:
            return datastore.data['settings']['application'].get('notification_format') or default_notification_format

        return v

    tags = datastore.get_all_tags_for_watch(uuid=watch.get('uuid'))
    if tags:
        for tag_uuid, tag in tags.items():
            if _group_notification_mode(tag) != GROUP_NOTIFICATION_MODE_FALLBACK:
                continue
            v = tag.get(var_name)
            if v and not tag.get('notification_muted'):
                return v

    if not system_fallback:
        return None

    if datastore.data['settings']['application'].get(var_name):
        return datastore.data['settings']['application'].get(var_name)

    # Otherwise could be defaults
    if var_name == 'notification_format':
        return USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH
    if var_name == 'notification_body':
        return default_notification_body
    if var_name == 'notification_title':
        return default_notification_title

    return None


def error_notification_senders(datastore, watch):
    """Where an error alert about this watch goes (a filter that is no longer on the page, a browser step that
    could not be run), as a list of dicts holding notification_urls and notification_format.

    The system-wide "Where to send errors?" list (notification_errors_urls) when it has something, in the system's
    format. Otherwise wherever a change on this watch is sent, watch > group > system (notification_senders())."""
    if not watch or watch.get('notification_muted'):
        return []

    app_settings = datastore.data['settings']['application']
    error_urls = app_settings.get('notification_errors_urls')
    if error_urls:
        logger.info(f"Using the custom error notification destination ('Where to send errors?', {len(error_urls)} URL(s)) "
                    f"for the error alert of watch {watch.get('uuid')}")
        return [{
            'notification_urls': error_urls,
            'notification_format': app_settings.get('notification_format') or default_notification_format,
        }]

    senders = notification_senders(datastore, watch)
    logger.info(f"No custom error notification destination set, the error alert of watch {watch.get('uuid')} goes where "
                f"its notifications go ({len(senders)} destination(s))")
    return [{'notification_urls': sender['notification_urls'], 'notification_format': sender['notification_format']}
            for sender in senders]


def group_notification_urls(datastore, watch, tag_uuids):
    """The notification URLs that the groups give to a watch without any of its own, for "Send test notification".

    The same groups as in notification_senders(): not one that is off or muted, the first one of the
    watch > group > system lookup, and every one that sends on its own.
    tag_uuids: the groups chosen in the form, which may not be saved yet. Groups that have the watch by their URL
    pattern are found here."""
    from changedetectionio.notification import GROUP_NOTIFICATION_MODE_FALLBACK, GROUP_NOTIFICATION_MODE_OFF

    by_pattern = set(datastore.get_all_tags_for_watch(uuid=watch.get('uuid'))) - set(watch.get('tags') or [])
    wanted = set(tag_uuids) | by_pattern
    urls = []
    fallback_found = False
    for tag_uuid, tag in datastore.data['settings']['application'].get('tags', {}).items():
        mode = _group_notification_mode(tag)
        if tag_uuid not in wanted or mode == GROUP_NOTIFICATION_MODE_OFF or tag.get('notification_muted') or not tag.get('notification_urls'):
            continue
        if mode == GROUP_NOTIFICATION_MODE_FALLBACK:
            if fallback_found:
                continue
            fallback_found = True
        urls += [u for u in tag['notification_urls'] if u not in urls]
    return urls


def notification_senders(datastore, watch):
    """Every notification a change on this watch sends, as a list of dicts holding
    notification_urls, notification_title, notification_body and notification_format.

    First the one found by the watch > group > system lookup, exactly as it has always
    worked. Then one for each of the watch's groups set to send on its own, with that
    group's own title, body and format (whatever the group leaves empty comes from the
    system settings). Such a group also stands in for the system-wide URLs, which are only
    there for when nothing else is sent, and a group set to replace the watch's
    notifications leaves the first one out altogether.
    """
    from changedetectionio.notification import (
        GROUP_NOTIFICATION_MODE_ADD,
        GROUP_NOTIFICATION_MODE_REPLACE,
        USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH,
        default_notification_body,
        default_notification_title,
    )
    if not watch:
        return []

    app_settings = datastore.data['settings']['application']
    group_senders = []
    replaces_watch = False
    for tag in (datastore.get_all_tags_for_watch(uuid=watch.get('uuid')) or {}).values():
        mode = _group_notification_mode(tag)
        # Only the groups that send on their own: not one that is off, nor one that is part of the lookup below
        if mode not in (GROUP_NOTIFICATION_MODE_ADD, GROUP_NOTIFICATION_MODE_REPLACE) or tag.get('notification_muted') or not tag.get('notification_urls'):
            continue
        n_format = tag.get('notification_format')
        if not n_format or n_format == USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH:
            n_format = app_settings.get('notification_format') or default_notification_format
        sender = {
            'notification_urls': tag.get('notification_urls'),
            'notification_title': tag.get('notification_title') or app_settings.get('notification_title') or default_notification_title,
            'notification_body': tag.get('notification_body') or app_settings.get('notification_body') or default_notification_body,
            'notification_format': n_format,
        }
        if sender not in group_senders:
            group_senders.append(sender)
        if mode == GROUP_NOTIFICATION_MODE_REPLACE:
            replaces_watch = True

    senders = []
    if not replaces_watch:
        urls = _check_cascading_vars(datastore, 'notification_urls', watch, system_fallback=not group_senders)
        if urls:
            senders.append({
                'notification_urls': urls,
                'notification_title': _check_cascading_vars(datastore, 'notification_title', watch),
                'notification_body': _check_cascading_vars(datastore, 'notification_body', watch),
                'notification_format': _check_cascading_vars(datastore, 'notification_format', watch),
            })

    return senders + [s for s in group_senders if s not in senders]


def watch_will_send_content_changed_notification(datastore, watch):
    """Single source of truth for: will a *content changed* notification actually be
    delivered for this watch?

    This mirrors exactly the decision the worker + send_content_changed_notification()
    make together: the watch must not be muted, and notification_senders() must find
    somewhere to send it. Anything that wants to know "is a notification
    going to fire?" (e.g. the worker deciding whether to spend tokens pre-computing the
    LLM change summary that fills the notification body) should ask here, so the answer
    can never drift from what actually gets sent.
    """
    if not watch or watch.get('notification_muted'):
        return False
    return bool(notification_senders(datastore, watch))


def _formattable_token(cls, text, state):
    token = str.__new__(cls, text)
    token.__dict__.update(state)
    return token


class FormattableToken(str):
    """A token that is a text and can be called for another form of it. Pickled as it is, __new__() of the classes
    below would make the text anew (from arguments that are gone)"""

    def __reduce__(self):
        return _formattable_token, (type(self), str(self), self.__dict__)


class FormattableTimestamp(FormattableToken):
    """
    A str subclass representing a formatted datetime. As a plain string it renders
    with the default format, but can also be called with a custom format argument
    in Jinja2 templates:

        {{ change_datetime }}                        → '2024-01-15 10:30:00 UTC'
        {{ change_datetime(format='%Y') }}           → '2024'
        {{ change_datetime(format='%A') }}           → 'Monday'
        {{ change_datetime(format='%Y-%m-%d') }}     → '2024-01-15'

    Being a str subclass means it is natively JSON serializable.
    """
    _DEFAULT_FORMAT = '%Y-%m-%d %H:%M:%S %Z'

    def __new__(cls, timestamp):
        dt = datetime.datetime.fromtimestamp(int(timestamp), tz=pytz.UTC)
        # The offset in force at that moment, not today's: with daylight saving they differ
        dt_local = dt.astimezone()
        try:
            formatted = dt_local.strftime(cls._DEFAULT_FORMAT)
        except Exception:
            formatted = dt_local.isoformat()
        instance = super().__new__(cls, formatted)
        instance._dt = dt_local
        return instance

    def __call__(self, format=_DEFAULT_FORMAT):
        try:
            return self._dt.strftime(format)
        except Exception:
            return self._dt.isoformat()


class FormattableExtract(FormattableToken):
    """
    A str subclass that holds only the extracted changed fragments from a diff.
    Used for {{diff_changed_from}} and {{diff_changed_to}} tokens.

        {{ diff_changed_from }}   → old value(s) only, e.g. "$99.99"
        {{ diff_changed_to }}     → new value(s) only, e.g. "$109.99"

    Multiple changed fragments are joined with newlines.
    Being a str subclass means it is natively JSON serializable.
    """
    def __new__(cls, prev_snapshot, current_snapshot, extract_fn, escape_output=False):
        if prev_snapshot or current_snapshot:
            from changedetectionio import diff as diff_module
            # word_diff=True is required — placemarker extraction regexes only exist in word-diff output
            raw = diff_module.render_diff(prev_snapshot or '', current_snapshot or '', word_diff=True)
            extracted = extract_fn(raw)
        else:
            extracted = ''
        if escape_output and extracted:
            # Placemarkers (@removed_PLACEMARKER_OPEN etc) contain no HTML chars,
            # so html_escape leaves them intact — they still get swapped to <span>
            # tags later by apply_service_tweaks. See GHSA-q8xq-qg4x-wphg.
            from markupsafe import escape as html_escape
            extracted = str(html_escape(extracted))
        instance = super().__new__(cls, extracted)
        return instance


def _truncate_diff_max_len(text: str, max_len: int) -> str:
    """
    Truncate a rendered diff string to at most ``max_len`` visible characters,
    appending ``'...'`` within the character limit only when truncation occurs.

    Internal diff placemarker tokens (``@added_PLACEMARKER_OPEN``, etc.) are
    excluded from the character count, never split mid-token, and any open
    placemarker is closed before ``'...'`` so downstream HTML/Markdown
    formatters receive balanced tags.
    """
    if max_len <= 0:
        return ''
    if not text:
        return text

    # Fast path: no placemarkers present (e.g. *_clean or diff_patch)
    if '_PLACEMARKER_' not in text:
        if len(text) <= max_len:
            return text
        if max_len <= 3:
            return '.' * max_len
        return text[:max_len - 3] + '...'

    from changedetectionio import diff as diff_module
    open_to_close = {
        diff_module.REMOVED_PLACEMARKER_OPEN: diff_module.REMOVED_PLACEMARKER_CLOSED,
        diff_module.ADDED_PLACEMARKER_OPEN: diff_module.ADDED_PLACEMARKER_CLOSED,
        diff_module.CHANGED_PLACEMARKER_OPEN: diff_module.CHANGED_PLACEMARKER_CLOSED,
        diff_module.CHANGED_INTO_PLACEMARKER_OPEN: diff_module.CHANGED_INTO_PLACEMARKER_CLOSED,
    }
    close_markers = set(open_to_close.values())
    all_markers = list(open_to_close.keys()) + list(close_markers)

    marker_re = re.compile('(' + '|'.join(re.escape(m) for m in all_markers) + ')')
    parts = marker_re.split(text)

    visible_len = sum(
        len(part) for part in parts
        if part and part not in open_to_close and part not in close_markers
    )
    if visible_len <= max_len:
        return text
    if max_len <= 3:
        return '.' * max_len

    budget = max_len - 3
    out = []
    open_stack = []

    for part in parts:
        if not part:
            continue
        if part in open_to_close:
            if budget == 0:
                break
            out.append(part)
            open_stack.append(open_to_close[part])
        elif part in close_markers:
            out.append(part)
            if open_stack and open_stack[-1] == part:
                open_stack.pop()
        else:
            if len(part) <= budget:
                out.append(part)
                budget -= len(part)
            else:
                if budget > 0:
                    out.append(part[:budget])
                    budget = 0
                break

    while open_stack:
        out.append(open_stack.pop())

    out.append('...')
    return ''.join(out)


class FormattableDiff(FormattableToken):
    """
    A str subclass representing a rendered diff. As a plain string it renders
    with the default options for that variant, but can be called with custom
    arguments in Jinja2 templates:

        {{ diff }}                                    → default diff output
        {{ diff(lines=5) }}                           → truncate to 5 lines
        {{ diff(max_len=1500) }}                      → truncate to 1500 chars (with '...' if truncated)
        {{ diff(added_only=true) }}                   → only show added lines
        {{ diff(removed_only=true) }}                 → only show removed lines
        {{ diff(context=3) }}                         → 3 lines of context around changes
        {{ diff(word_diff=false) }}                   → line-level diff instead of word-level
        {{ diff(lines=10, added_only=true) }}         → combine args
        {{ diff_added(lines=5, context=2, max_len=1500) }} → works on any diff_* variant too

    Being a str subclass means it is natively JSON serializable.
    """
    def __new__(cls, prev_snapshot, current_snapshot, escape_output=False, **base_kwargs):
        if prev_snapshot or current_snapshot:
            from changedetectionio import diff as diff_module
            rendered = diff_module.render_diff(prev_snapshot, current_snapshot, **base_kwargs)
        else:
            rendered = ''
        if escape_output and rendered:
            # Placemarkers (@removed_PLACEMARKER_OPEN etc) contain no HTML chars,
            # so html_escape leaves them intact — they still get swapped to <span>
            # tags later by apply_service_tweaks. See GHSA-q8xq-qg4x-wphg.
            from markupsafe import escape as html_escape
            rendered = str(html_escape(rendered))
        instance = super().__new__(cls, rendered)
        instance._prev = prev_snapshot
        instance._current = current_snapshot
        instance._base_kwargs = base_kwargs
        instance._escape_output = escape_output
        return instance

    def __call__(self, lines=None, added_only=False, removed_only=False, context=0,
                 word_diff=None, case_insensitive=False, ignore_junk=False, max_len=None):
        from changedetectionio import diff as diff_module
        kwargs = dict(self._base_kwargs)

        if added_only:
            kwargs['include_removed'] = False
        if removed_only:
            kwargs['include_added'] = False
        if context:
            kwargs['context_lines'] = int(context)
        if word_diff is not None:
            kwargs['word_diff'] = bool(word_diff)
        if case_insensitive:
            kwargs['case_insensitive'] = True
        if ignore_junk:
            kwargs['ignore_junk'] = True

        result = diff_module.render_diff(self._prev or '', self._current or '', **kwargs)

        if lines is not None:
            result = '\n'.join(result.splitlines()[:int(lines)])

        if max_len is not None:
            result = _truncate_diff_max_len(result, int(max_len))

        if self._escape_output and result:
            from markupsafe import escape as html_escape
            result = str(html_escape(result))

        return result



# What is passed around as notification context, also used as the complete list of valid {{ tokens }}
class NotificationContextData(dict):
    def __init__(self, initial_data=None, **kwargs):
        # ValidateJinja2Template() validates against the keynames of this dict to check for valid tokens in the body (user submission)
        super().__init__({
            'base_url': None,
            'change_datetime': FormattableTimestamp(time.time()),
            'current_snapshot': None,
            'diff': FormattableDiff('', ''),
            'diff_clean': FormattableDiff('', '', include_change_type_prefix=False),
            'diff_added': FormattableDiff('', '', include_removed=False),
            'diff_added_clean': FormattableDiff('', '', include_removed=False, include_change_type_prefix=False),
            'diff_full': FormattableDiff('', '', include_equal=True),
            'diff_full_clean': FormattableDiff('', '', include_equal=True, include_change_type_prefix=False),
            'diff_patch': FormattableDiff('', '', patch_format=True),
            'diff_removed': FormattableDiff('', '', include_added=False),
            'diff_removed_clean': FormattableDiff('', '', include_added=False, include_change_type_prefix=False),
            'diff_changed_from': FormattableExtract('', '', extract_fn=lambda x: x),
            'diff_changed_to': FormattableExtract('', '', extract_fn=lambda x: x),
            'diff_url': None,
            # Always the raw +/- diff regardless of LLM summary override (populated in handler.py from {{diff}})
            'raw_diff': FormattableDiff('', ''),
            'markup_text_links_to_html_links': False, # If automatic conversion of plaintext to HTML should happen
            # Safe-empty default so restock tokens ({{ restock.price }} etc.) are a valid,
            # non-crashing token for every watch. Restock watches override this via
            # processors/restock_diff extra_notification_token_values().
            'restock': {}, #@TODO ! should be fixed in a refactor of all processor types, maybe fetching a empty key returns null or even restock (or similar) should actually come from the JSON in the datadir processor-restock-diff.json etc
            'notification_timestamp': time.time(),
            'prev_snapshot': None,
            'preview_url': None,
            'screenshot': None,
            'timestamp_from': None,
            'timestamp_to': None,
            'triggered_text': None,
            'llm_summary': None,     # AI plain-English summary of what changed (requires AI intent to be configured)
            'llm_intent': None,      # The intent that was evaluated (watch-level or inherited from tag)
            'uuid': 'XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX',  # Converted to 'watch_uuid' in create_notification_parameters
            'watch_mime_type': None,
            'watch_tag': None,
            'watch_title': None,
            'watch_url': 'https://WATCH-PLACE-HOLDER/',
            'watch_open_url': 'https://WATCH-PLACE-HOLDER/',  # watch['link_to_open'] when set, otherwise the same as watch_url
            'watch_uuid': 'XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX',  # Converted to 'watch_uuid' in create_notification_parameters
        })

        # Apply any initial data passed in
        self.update({'watch_uuid': self.get('uuid')})
        if initial_data:
            self.update(initial_data)

        # Apply any keyword arguments
        if kwargs:
            self.update(kwargs)

        n_format = self.get('notification_format')
        if n_format and not valid_notification_formats.get(n_format):
            raise ValueError(f'Invalid notification format: "{n_format}"')

    def set_random_for_validation(self):
        import random, string
        """Randomly fills all dict keys with random strings (for validation/testing). 
        So we can test the output in the notification body
        """
        for key in self.keys():
            if key in ['uuid', 'time', 'watch_uuid', 'change_datetime'] or key.startswith('diff'):
                continue
            rand_str = 'RANDOM-PLACEHOLDER-'+''.join(random.choices(string.ascii_letters + string.digits, k=12))
            self[key] = rand_str

    def __setitem__(self, key, value):
        if key == 'notification_format' and isinstance(value, str) and not value.startswith('RANDOM-PLACEHOLDER-'):
            if not valid_notification_formats.get(value):
                raise ValueError(f'Invalid notification format: "{value}"')

        super().__setitem__(key, value)

def add_rendered_diff_to_notification_vars(notification_scan_text:str, prev_snapshot:str, current_snapshot:str, word_diff:bool, escape_output:bool=False):
    """
    Efficiently renders only the diff placeholders that are actually used in the notification text.

    Scans the notification template for diff placeholder usage (diff, diff_added, diff_clean, etc.)
    and only renders those specific variants, avoiding expensive render_diff() calls for unused placeholders.
    Uses LRU caching to avoid duplicate renders when multiple placeholders share the same arguments.

    Args:
        notification_scan_text: The notification template text to scan for placeholders
        prev_snapshot: Previous version of content for diff comparison
        current_snapshot: Current version of content for diff comparison
        word_diff: Whether to use word-level (True) or line-level (False) diffing
        escape_output: If True, the rendered diff output is HTML-escaped. Used for HTML-format
            notifications so attacker-controlled page content can't inject live markup.
            Both the cached str representation and the result of {{ diff(...) }} calls are escaped.

    Returns:
        dict: Only the diff placeholders that were found in notification_scan_text, with rendered content
    """
    import re

    now = time.time()

    # Define base kwargs for each diff variant — these become the stored defaults
    # on the FormattableDiff object, so {{ diff(lines=5) }} overrides on top of them
    diff_specs = {
        'diff': {'word_diff': word_diff},
        'diff_clean': {'word_diff': word_diff, 'include_change_type_prefix': False},
        'diff_added': {'word_diff': word_diff, 'include_removed': False},
        'diff_added_clean': {'word_diff': word_diff, 'include_removed': False, 'include_change_type_prefix': False},
        'diff_full': {'word_diff': word_diff, 'include_equal': True},
        'diff_full_clean': {'word_diff': word_diff, 'include_equal': True, 'include_change_type_prefix': False},
        'diff_patch': {'word_diff': word_diff, 'patch_format': True},
        'diff_removed': {'word_diff': word_diff, 'include_added': False},
        'diff_removed_clean': {'word_diff': word_diff, 'include_added': False, 'include_change_type_prefix': False},
    }

    from changedetectionio.diff import extract_changed_from, extract_changed_to
    extract_specs = {
        'diff_changed_from': extract_changed_from,
        'diff_changed_to':   extract_changed_to,
    }

    ret = {}
    rendered_count = 0
    # Only create FormattableDiff/FormattableExtract objects for diff keys actually used in the notification text
    for key in NotificationContextData().keys():
        if not key.startswith('diff'):
            continue
        pattern = rf"(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_])"
        if not re.search(pattern, notification_scan_text, re.IGNORECASE):
            continue
        if key in diff_specs:
            ret[key] = FormattableDiff(prev_snapshot, current_snapshot, escape_output=escape_output, **diff_specs[key])
            rendered_count += 1
        elif key in extract_specs:
            ret[key] = FormattableExtract(prev_snapshot, current_snapshot, extract_fn=extract_specs[key], escape_output=escape_output)
            rendered_count += 1

    if rendered_count:
        logger.trace(f"Rendered {rendered_count} diff placeholder(s) {sorted(ret.keys())} in {time.time() - now:.3f}s")

    return ret

def set_basic_notification_vars(current_snapshot, prev_snapshot, watch, triggered_text, timestamp_changed=None):

    n_object = {
        'current_snapshot': current_snapshot,
        'prev_snapshot': prev_snapshot,
        'screenshot': watch.get_screenshot() if watch and watch.get('notification_screenshot') else None,
        'change_datetime': FormattableTimestamp(timestamp_changed) if timestamp_changed else None,
        'triggered_text': triggered_text,
        'uuid': watch.get('uuid') if watch else None,
        'watch_url': watch.get('url') if watch else None,
        'watch_open_url': (watch.open_link_override or watch.get('url')) if watch else None,
        'watch_uuid': watch.get('uuid') if watch else None,
        'watch_mime_type': watch.get('content-type')
    }

    # The \n's in the content from the above will get converted to <br> etc depending on the notification format

    if watch:
        n_object.update(watch.extra_notification_token_values())

    return n_object

class NotificationService:
    """
    Standalone notification service that handles all notification functionality
    previously embedded in the update_worker class
    """
    
    def __init__(self, datastore, notification_q, job_id=None):
        self.datastore = datastore
        self.notification_q = notification_q
        # The ID of the check that makes these notifications, kept with each of them
        self.job_id = job_id

    def _enqueue(self, n_object):
        """For sending: through the application's notification queue handler (the file queue by default, see
        notification_delivery/), or straight onto a queue that is not the application's own."""
        from changedetectionio import notification_delivery
        if self.job_id:
            n_object['job_id'] = self.job_id
        handler = notification_delivery.handler_for(self.notification_q)
        if handler:
            return handler.put(n_object)
        return self.notification_q.put(n_object)
    
    def queue_notification_for_watch(self, n_object: NotificationContextData, watch, date_index_from=-2, date_index_to=-1):
        """
        Queue a notification for a watch with full diff rendering and template variables
        """
        from changedetectionio.notification import USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH

        if not isinstance(n_object, NotificationContextData):
            raise TypeError(f"Expected NotificationContextData, got {type(n_object)}")

        dates = []
        trigger_text = ''

        if watch:
            watch_history = watch.history
            dates = list(watch_history.keys())
            trigger_text = watch.get('trigger_text', [])

        # Add text that was triggered
        if len(dates):
            snapshot_contents = watch.get_history_snapshot(timestamp=dates[-1])
        else:
            snapshot_contents = "No snapshot/history available, the watch should fetch atleast once."

        # If we ended up here with "System default"
        if n_object.get('notification_format') == USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH:
            n_object['notification_format'] = self.datastore.data['settings']['application'].get('notification_format')


        triggered_text = ''
        if len(trigger_text):
            from . import html_tools
            triggered_text = html_tools.get_triggered_text(content=snapshot_contents, trigger_text=trigger_text)
            if triggered_text:
                triggered_text = '\n'.join(triggered_text)

        # Could be called as a 'test notification' with only 1 snapshot available
        prev_snapshot = "Example text: example test\nExample text: change detection is cool\nExample text: some more examples\n"
        current_snapshot = "Example text: example test\nExample text: change detection is fantastic\nExample text: even more examples\nExample text: a lot more examples"

        if len(dates) > 1:
            prev_snapshot = watch.snapshot_to_diff_from(watch.get_history_snapshot(timestamp=dates[date_index_from]))
            current_snapshot = watch.get_history_snapshot(timestamp=dates[date_index_to])


        n_object.update(set_basic_notification_vars(current_snapshot=current_snapshot,
                                                    prev_snapshot=prev_snapshot,
                                                    watch=watch,
                                                    triggered_text=triggered_text,
                                                    timestamp_changed=dates[date_index_to]))

        if self.notification_q:
            logger.debug("Queued notification for sending")
            self._enqueue(n_object)
        else:
            logger.debug("Not queued, no queue defined. Just returning processed data")
            return n_object

    def send_content_changed_notification(self, watch_uuid):
        """
        Send notification when content changes are detected
        """
        watch = self.datastore.data['watching'].get(watch_uuid)
        if not watch:
            return

        watch_history = watch.history
        dates = list(watch_history.keys())
        # Theoretically it's possible that this could be just 1 long,
        # - In the case that the timestamp key was not unique
        if len(dates) == 1:
            raise ValueError(
                "History index had 2 or more, but only 1 date loaded, timestamps were not unique? maybe two of the same timestamps got written, needs more delay?"
            )

        # One notification per sender - the watch > group > system lookup as ever, plus any
        # group that sends on its own (see notification_senders())
        senders = notification_senders(self.datastore, watch)
        queued = False
        if senders:
            queued = True

            count = watch.get('notification_alert_count', 0) + 1
            self.datastore.update_watch(uuid=watch_uuid, update_obj={'notification_alert_count': count})

            for sender in senders:
                n_object = NotificationContextData()
                n_object.update(sender)

                # Attach LLM results so notification tokens render correctly
                n_object['_llm_result'] = watch.get('_llm_result')
                n_object['_llm_intent'] = watch.get('_llm_intent', '')
                n_object['_llm_change_summary'] = watch.get('_llm_change_summary', '')

                self.queue_notification_for_watch(n_object=n_object, watch=watch)

        return queued

    def send_filter_failure_notification(self, watch_uuid):
        """
        Send notification when CSS/XPath filters fail consecutively
        """
        threshold = self.datastore.data['settings']['application'].get('filter_failure_notification_threshold_attempts')
        watch = self.datastore.data['watching'].get(watch_uuid)
        if not watch:
            return

        filter_list = ", ".join(watch['include_filters'])
        # @todo - This could be a markdown template on the disk, apprise will convert the markdown to HTML+Plaintext parts in the email, and then 'markup_text_links_to_html_links' is not needed
        body = f"""Hello,

Your configured CSS/xPath filters of '{filter_list}' for {{{{watch_url}}}} did not appear on the page after {threshold} attempts.

It's possible the page changed layout and the filter needs updating ( Try the 'Visual Selector' tab )

Edit link: {{{{base_url}}}}/edit/{{{{watch_uuid}}}}

Thanks - Your omniscient changedetection.io installation.
"""

        if self._queue_error_notification(
                watch,
                title='Changedetection.io - Alert - CSS/xPath filter was not present in the page',
                body=body,
                extra={'screenshot': None}):
            logger.debug(f"Sent filter not found notification for {watch_uuid}")
        else:
            logger.debug(f"NOT sending filter not found notification for {watch_uuid} - muted, or no notification URLs")

    def _queue_error_notification(self, watch, title, body, extra=None):
        """Queue an error alert about this watch to everywhere error_notification_senders() says, True when
        anything was queued."""
        senders = error_notification_senders(self.datastore, watch)
        for sender in senders:
            n_object = NotificationContextData({
                'notification_title': title,
                'notification_body': body,
                'notification_format': sender['notification_format'],
                'notification_urls': sender['notification_urls'],
            })
            n_object['markup_text_links_to_html_links'] = (n_object.get('notification_format') or '').startswith('html')
            n_object.update({
                'watch_url': watch['url'],
                'watch_open_url': watch.open_link_override or watch['url'],
                'uuid': watch.get('uuid'),
            })
            n_object.update(extra or {})
            self._enqueue(n_object)
        return bool(senders)

    def send_step_failure_notification(self, watch_uuid, step_n):
        """
        Send notification when browser steps fail consecutively
        """
        watch = self.datastore.data['watching'].get(watch_uuid, False)
        if not watch:
            return
        threshold = self.datastore.data['settings']['application'].get('filter_failure_notification_threshold_attempts')

        step = step_n
        # @todo - This could be a markdown template on the disk, apprise will convert the markdown to HTML+Plaintext parts in the email, and then 'markup_text_links_to_html_links' is not needed

        # {{{{ }}}} because this will be Jinja2 {{ }} tokens
        body = f"""Hello,
        
Your configured browser step at position {step} for the web page watch {{{{watch_url}}}} did not appear on the page after {threshold} attempts, did the page change layout?

The element may have moved and needs editing, or does it need a delay added?

Edit link: {{{{base_url}}}}/edit/{{{{watch_uuid}}}}

Thanks - Your omniscient changedetection.io installation.
"""

        if self._queue_error_notification(
                watch,
                title=f"Changedetection.io - Alert - Browser step at position {step} could not be run",
                body=body):
            logger.error(f"Sent step not found notification for {watch_uuid}")


# Convenience functions for creating notification service instances
def create_notification_service(datastore, notification_q, job_id=None):
    """
    Factory function to create a NotificationService instance
    """
    return NotificationService(datastore, notification_q, job_id=job_id)
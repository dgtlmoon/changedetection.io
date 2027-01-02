"""The public API for changedetection.io plugins.

Plugins should import only from this module. Everything else in the changedetectionio package
is internal and may change between releases without notice; names exported here follow the
deprecation policy in PLUGIN_ROADMAP.md (deprecated names keep working, with a logged warning,
for at least two minor releases).

    from changedetectionio.plugin_api import hookimpl

    @hookimpl
    def ui_edit_stats_extras(watch):
        return "<p>Hello from my plugin</p>"

Register the module under the "changedetectionio" entry-point group in your package's
pyproject.toml so it's discovered at startup:

    [project.entry-points.changedetectionio]
    my_plugin = "my_package.plugin"

The available hooks and their arguments are documented on ChangeDetectionSpec in
changedetectionio/pluggy_interface.py.

Keep plugin modules cheap to import: they're loaded at startup in every instance, so import
heavy dependencies inside your hook functions instead of at the top of the module.

A plugin that raises is logged and counted, and the hook carries on with the other plugins,
so one broken plugin can't stop checks from running.
"""
import inspect
from typing import TYPE_CHECKING

import pluggy

from changedetectionio.browser_lifecycle import BrowserConfigSection, BrowserRequest, BrowserResponse
from changedetectionio.plugin_settings import (SettingsSection, clear_plugin_state, get_plugin_state, queue_recheck,
                                               resolved_plugin_settings, set_plugin_state)

# Defined here, not imported from pluggy_interface: that module loads the built-in plugins at import
# time, and they import hookimpl from here, so importing plugin_api first would be a circular import.
# pluggy_interface imports it from here instead. Must stay the same namespace as PLUGIN_NAMESPACE there.
hookimpl = pluggy.HookimplMarker("changedetectionio")

# Version of this public API, not of changedetection.io. Below 1.0 it can still change between
# minor versions; from 1.0 on, breaking changes mean a major version bump.
PLUGIN_API_VERSION = "0.12.0"


async def await_me_maybe(value):
    """Return `value`, awaiting it first if it's awaitable.

    Hook implementations may be plain functions or `async def` coroutines, so core code that
    calls an async-capable hook passes each result through this helper.
    """
    if inspect.isawaitable(value):
        return await value
    return value


async def gather_hook_results(results):
    """Await every awaitable in a list of hook results, in order, and drop the None results."""
    resolved = []
    for result in results or []:
        result = await await_me_maybe(result)
        if result is not None:
            resolved.append(result)
    return resolved


# Exported lazily (see __getattr__ below) so importing plugin_api stays cheap: these pull in the
# fetchers, lxml etc, and pluggy_interface imports would otherwise go circular.
#   difference_detection_processor - base class of a processor plugin's perform_site_check
#   get_resolved_processor_config  - (config, source) for a watch's processor, tag override wins
#   html_to_text                   - HTML to plain text, the same conversion the built-in processors use
#                                    (fetch_url() in it fetches any URL, safely)
#   Watch                          - base class of a processor plugin's own Watch, e.g. for snapshot_to_diff_from()
#   UrlFetchFailed                 - what fetch_url() raises when there was no answer
#   BrowserConnectError            - and when the browser of the watch isn't there (with_watch_fetcher=True)
#   text_difference_detection_processor - base class for a processor that makes its own text (a report): set self.fetcher.content
#                                    and the filters, triggers and conditions of text watches work on it
#   ProcessorException             - raise it with message= and url=, the message is shown as the error of the watch
#   UnchangedSinceLastCheck        - raise it in run_changedetection() when there is nothing new, no snapshot is made
#   set_watch_minitext_status      - (watch, text), the small text in the watch list while a check runs
#   WatchEditForm                  - base class of the processor_settings_form in a processor plugin's forms.py
#   StringListField                - form field with one value on each line, its data is a list
#   Fetcher                        - base class of a register_content_fetcher fetcher
#   load_plugin_settings           - (datastore_path, plugin_id) -> the dict saved from your plugin_settings_tab
#   load_watch_plugin_settings     - (watch, plugin_id) -> the dict saved from your ui_edit_request_settings form
#   save_watch_plugin_settings     - (watch, plugin_id, dict), e.g. to keep state for one watch (written atomically)
#   Non200ErrorCodeReceived        - what a fetcher raises when the site answers with an error status (.status_code)
#   TimeBetweenCheckForm           - the weeks/days/hours/minutes/seconds recheck time widget, for FormField() in a
#                                    plugin_settings_tab form (render_kw={'class': 'time-check-widget'} styles it)
#   time_between_check_to_seconds  - that widget's saved dict as seconds
if TYPE_CHECKING:
    # Never runs, only tells linters/IDEs/type checkers what the lazy exports below are
    from changedetectionio.content_fetchers.base import Fetcher
    from changedetectionio.content_fetchers.exceptions import (
        BrowserConnectError,
        Non200ErrorCodeReceived,
        UrlFetchFailed,
        checksumFromPreviousCheckWasTheSame as UnchangedSinceLastCheck,
    )
    from changedetectionio.forms import StringListField, TimeBetweenCheckForm, processor_text_json_diff_form as WatchEditForm
    from changedetectionio.model.Watch import model as Watch, time_between_check_to_seconds
    from changedetectionio.html_tools import html_to_text
    from changedetectionio.pluggy_interface import load_plugin_settings, load_watch_plugin_settings, save_watch_plugin_settings
    from changedetectionio.processors import get_resolved_processor_config
    from changedetectionio.processors.base import difference_detection_processor
    from changedetectionio.processors.exceptions import ProcessorException
    from changedetectionio.processors.text_json_diff.processor import perform_site_check as text_difference_detection_processor
    from changedetectionio.worker import set_watch_minitext_status

_LAZY_EXPORTS = {
    'Fetcher': 'changedetectionio.content_fetchers.base',
    'load_plugin_settings': 'changedetectionio.pluggy_interface',
    'load_watch_plugin_settings': 'changedetectionio.pluggy_interface',
    'save_watch_plugin_settings': 'changedetectionio.pluggy_interface',
    'Non200ErrorCodeReceived': 'changedetectionio.content_fetchers.exceptions',
    'BrowserConnectError': 'changedetectionio.content_fetchers.exceptions',
    'UrlFetchFailed': 'changedetectionio.content_fetchers.exceptions',
    'TimeBetweenCheckForm': 'changedetectionio.forms',
    # module:name when it is called something else there
    'Watch': 'changedetectionio.model.Watch:model',
    'WatchEditForm': 'changedetectionio.forms:processor_text_json_diff_form',
    'StringListField': 'changedetectionio.forms',
    'ProcessorException': 'changedetectionio.processors.exceptions',
    'UnchangedSinceLastCheck': 'changedetectionio.content_fetchers.exceptions:checksumFromPreviousCheckWasTheSame',
    'set_watch_minitext_status': 'changedetectionio.worker',
    'text_difference_detection_processor': 'changedetectionio.processors.text_json_diff.processor:perform_site_check',
    'time_between_check_to_seconds': 'changedetectionio.model.Watch',
    'difference_detection_processor': 'changedetectionio.processors.base',
    'get_resolved_processor_config': 'changedetectionio.processors',
    'html_to_text': 'changedetectionio.html_tools',
}


def __getattr__(name):
    if name in _LAZY_EXPORTS:
        import importlib
        module_name, _, name_there = _LAZY_EXPORTS[name].partition(':')
        value = getattr(importlib.import_module(module_name), name_there or name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    'BrowserConfigSection',
    'BrowserRequest',
    'BrowserResponse',
    'Fetcher',
    'Non200ErrorCodeReceived',
    'PLUGIN_API_VERSION',
    'ProcessorException',
    'SettingsSection',
    'StringListField',
    'TimeBetweenCheckForm',
    'UnchangedSinceLastCheck',
    'BrowserConnectError',
    'UrlFetchFailed',
    'Watch',
    'WatchEditForm',
    'clear_plugin_state',
    'get_plugin_state',
    'queue_recheck',
    'resolved_plugin_settings',
    'set_plugin_state',
    'await_me_maybe',
    'difference_detection_processor',
    'gather_hook_results',
    'get_resolved_processor_config',
    'hookimpl',
    'html_to_text',
    'load_plugin_settings',
    'load_watch_plugin_settings',
    'save_watch_plugin_settings',
    'set_watch_minitext_status',
    'text_difference_detection_processor',
    'time_between_check_to_seconds',
]

"""A group can choose the processor, the fetch method (browser), the proxy and the recheck time for its watches.

For each of them, the group says how its choice relates to the watch's own:

  'off'      - not used. The default, so a group changes nothing until it is switched on, and a browser or
               proxy can be set up on a group ahead of time and turned on when it is needed.
  'fallback' - used only when the watch has none of its own (left on the system default)
  'replace'  - used instead of the watch's own

Order: a 'replace' group, then the watch's own, then a 'fallback' group, then the system default.

A watch in several groups that would decide the same setting differently is a conflict: the order of a watch's
groups is not something to rely on, so nothing is picked. See watch_check_conflict_proxy_request_timecheck(), asked
before a check fetches anything, check_group_change_for_conflicts() when a group is saved and watch_validate() when a
watch is saved (the page and the API).

Fetch method and proxy are core's own implementation of the fetch_route_alter hook, see
pluggy_interface.resolve_fetch_route(). The recheck time is read directly by the scheduler, which asks for every
watch on every pass, see groups_with_recheck_time() and recheck_time_group_choice().

The processor is asked for with watch.processor_in_use, everywhere: it is not only what checks the watch but also
which history, settings file and Watch class it has. watch['processor'] stays the watch's own choice. That one is
always set, so for 'fallback' a watch "has none of its own" when it is on the default, text_json_diff.
"""
import os
from typing import Iterator, NamedTuple, Optional

from changedetectionio.plugin_api import hookimpl
from changedetectionio.strtobool import strtobool

GROUP_SETTING_MODE_OFF = 'off'
GROUP_SETTING_MODE_FALLBACK = 'fallback'
GROUP_SETTING_MODE_REPLACE = 'replace'

FETCH_BACKEND_GROUP_MODE_FIELD = 'fetch_backend_group_mode'
PROXY_GROUP_MODE_FIELD = 'proxy_group_mode'
# One mode for the interval and the time schedule together, a watch also has one switch for both
RECHECK_TIME_GROUP_MODE_FIELD = 'time_between_check_group_mode'
PROCESSOR_GROUP_MODE_FIELD = 'processor_group_mode'

GROUP_MODE_FIELDS = (PROCESSOR_GROUP_MODE_FIELD, FETCH_BACKEND_GROUP_MODE_FIELD, PROXY_GROUP_MODE_FIELD,
                     RECHECK_TIME_GROUP_MODE_FIELD)

DEFAULT_PROCESSOR = 'text_json_diff'


class GroupChoice(NamedTuple):
    value: object
    group: dict
    # True when the group is used instead of the watch's own, so the watch's choice has no effect
    replaces_watch: bool


def is_fetch_backend_set(value):
    return bool(value) and value != 'system'


def is_processor_set(value):
    """For a group. One that is not installed (a plugin that was removed) still counts: the check then says that it is
    missing, the same as for a watch that chose it itself, and does not quietly go on with another processor."""
    from changedetectionio.processors import is_plain_processor_name
    return is_plain_processor_name(value)


def watch_has_own_processor(value):
    return bool(value) and value != DEFAULT_PROCESSOR


def is_proxy_set(value, proxy_list):
    """A proxy that exists, or 'no-proxy' where that is allowed. One that was removed counts as not set."""
    if value == 'no-proxy':
        return bool(strtobool(os.getenv('ENABLE_NO_PROXY_OPTION', 'True')))
    return bool(value) and value in (proxy_list or {})


class SwitchedOnGroups(NamedTuple):
    # uuid -> GroupChoice, made once so that asking for a watch creates nothing
    choices: dict
    # (uuid, GroupChoice, Tag.url_matcher()) of the ones that also apply by URL pattern, only those are matched
    # against a watch's URL
    with_url_pattern: list


def _switched_on_groups(datastore, mode_field, has_value, value_of) -> Optional[SwitchedOnGroups]:
    """The groups that are switched on for this setting and have something to give, None when there are none."""
    return _switched_on_of(datastore.data['settings']['application'].get('tags') or {}, mode_field, has_value, value_of)


def _switched_on_of(all_groups, mode_field, has_value, value_of) -> Optional[SwitchedOnGroups]:
    choices = {}
    for uuid, group in all_groups.items():
        mode = group.get(mode_field)
        if mode in (GROUP_SETTING_MODE_FALLBACK, GROUP_SETTING_MODE_REPLACE) and has_value(group):
            choices[uuid] = GroupChoice(value_of(group), group, mode == GROUP_SETTING_MODE_REPLACE)
    if not choices:
        return None
    with_url_pattern = []
    for uuid, choice in choices.items():
        matcher = _url_matcher_of(choice.group)
        if matcher:
            with_url_pattern.append((uuid, choice, matcher))
    return SwitchedOnGroups(choices, with_url_pattern)


def _first_choice(watch, candidates: SwitchedOnGroups) -> Optional[GroupChoice]:
    """The first group that replaces the watch's own, else the first one that is a fallback (the caller then looks
    at whether the watch has its own), else None. Groups in the order of the watch's own list, then the ones
    applied by URL pattern."""
    choices = candidates.choices
    assigned = watch.get('tags') or ()
    fallback = None
    for uuid in assigned:
        choice = choices.get(uuid)
        if choice:
            if choice.replaces_watch:
                return choice
            if fallback is None:
                fallback = choice

    if candidates.with_url_pattern:
        watch_url = (watch.get('url') or '').lower()
        if watch_url:
            for uuid, choice, matches in candidates.with_url_pattern:
                if uuid not in assigned and matches(watch_url):
                    if choice.replaces_watch:
                        return choice
                    if fallback is None:
                        fallback = choice

    return fallback


def _group_choice(watch, datastore, field, mode_field, is_set) -> Optional[GroupChoice]:
    """The group that decides this setting for the watch, None when it stays the watch's own or the system's."""
    # Most installations have no group that is switched on, so look for those before any URL matching
    candidates = _groups_that_decide(datastore, field, mode_field, is_set)
    if not candidates:
        return None
    choice = _first_choice(watch, candidates)
    if choice and not choice.replaces_watch and is_set(watch.get(field)):
        return None
    return choice


def _groups_that_decide(datastore, field, mode_field, is_set) -> Optional[SwitchedOnGroups]:
    """The groups switched on to decide `field` with a value that can be used. The same for every watch, so a list
    of watches goes through the groups once and not once for each watch (see listing_scope)."""
    from changedetectionio.listing_scope import once_per_listing
    return once_per_listing(('groups_that_decide', id(datastore), field),
                            lambda: _switched_on_groups(datastore, mode_field,
                                                        has_value=lambda group: is_set(group.get(field)),
                                                        value_of=lambda group: group.get(field)))


def processor_group_choice(watch, data) -> Optional[GroupChoice]:
    """The group that decides the processor of this watch, None when it stays the watch's own. See
    watch.processor_in_use. `data` is datastore.data, which is what a watch has at hand (also while loading)."""
    try:
        all_groups = data['settings']['application'].get('tags')
    except (KeyError, TypeError, AttributeError):
        return None
    if not all_groups:
        return None
    from changedetectionio.listing_scope import once_per_listing
    candidates = once_per_listing(('groups_that_decide_processor', id(data)),
                                  lambda: _switched_on_of(all_groups, PROCESSOR_GROUP_MODE_FIELD,
                                                          has_value=lambda group: is_processor_set(group.get('processor')),
                                                          value_of=lambda group: group.get('processor')))
    if not candidates:
        return None
    choice = _first_choice(watch, candidates)
    if choice and not choice.replaces_watch and watch_has_own_processor(watch.get('processor')):
        return None
    return choice


def groups_decide_fetch_route(datastore) -> bool:
    """Whether any group is switched on to decide the fetch method or the proxy of its watches (fetch_route_alter
    below changes nothing when none is)."""
    proxy_list = getattr(datastore, 'proxy_list', None)
    return bool(_groups_that_decide(datastore, 'fetch_backend', FETCH_BACKEND_GROUP_MODE_FIELD, is_fetch_backend_set)
                or _groups_that_decide(datastore, 'proxy', PROXY_GROUP_MODE_FIELD, lambda value: is_proxy_set(value, proxy_list)))


def group_with_proxy_that_is_gone(watch, datastore) -> Optional[GroupChoice]:
    """The group that is switched on to decide this watch's proxy with one that no longer exists (.value is the
    key it has stored), None when there is no such group. For telling the user, see processors/base.py: the lookup
    itself (fetch_route_alter below) passes such a group over."""
    proxy_list = getattr(datastore, 'proxy_list', None)
    # Same lookup as for the proxy that is used, with a key that is stored but gone still counting as a choice
    candidates = _switched_on_groups(datastore, PROXY_GROUP_MODE_FIELD,
                                     has_value=lambda group: bool(group.get('proxy')),
                                     value_of=lambda group: group.get('proxy'))
    if not candidates:
        return None
    choice = _first_choice(watch, candidates)
    if not choice or choice.value == 'no-proxy' or is_proxy_set(choice.value, proxy_list):
        return None
    if not choice.replaces_watch and is_proxy_set(watch.get('proxy'), proxy_list):
        return None
    return choice


def group_recheck_seconds(group) -> int:
    from changedetectionio.model.Watch import time_between_check_to_seconds
    return time_between_check_to_seconds(group.get('time_between_check'))


def group_time_schedule_limit(group) -> Optional[dict]:
    """The group's time schedule when it is enabled."""
    time_schedule_limit = group.get('time_schedule_limit')
    return time_schedule_limit if time_schedule_limit and time_schedule_limit.get('enabled') else None


def is_recheck_time_set(group) -> bool:
    """An interval, a time schedule, or both. With only a schedule the interval stays the system's."""
    return bool(group_recheck_seconds(group) or group_time_schedule_limit(group))


def groups_with_recheck_time(datastore) -> Optional[SwitchedOnGroups]:
    """The groups whose recheck time is switched on, None when there are none. The scheduler gets this once per
    pass and hands it to recheck_time_group_choice() for every watch: everything about the groups is worked out
    here, so per watch it is a lookup of the watch's own group list."""
    return _switched_on_groups(datastore, RECHECK_TIME_GROUP_MODE_FIELD,
                               has_value=is_recheck_time_set, value_of=group_recheck_seconds)


def recheck_time_group_choice(watch, candidates: Optional[SwitchedOnGroups]) -> Optional[GroupChoice]:
    """The group that decides the recheck interval (.value, seconds) and time schedule (of .group) for this watch,
    None when they stay the watch's own or the system's. A watch has its own when 'Use global settings' is not
    ticked."""
    if not candidates:
        return None
    choice = _first_choice(watch, candidates)
    if choice and not choice.replaces_watch and not watch.get('time_between_check_use_default'):
        return None
    return choice


def changed_by(choice: GroupChoice):
    return {
        'label': choice.group.get('title'),
        'group_uuid': choice.group.get('uuid'),
        'replaces_watch': choice.replaces_watch,
    }


@hookimpl
def fetch_route_alter(watch, datastore, route):
    choice = _group_choice(watch, datastore, 'fetch_backend', FETCH_BACKEND_GROUP_MODE_FIELD, is_fetch_backend_set)
    if choice:
        route['fetch_backend'] = choice.value
        route['changed_by']['fetch_backend'] = changed_by(choice)

    proxy_list = getattr(datastore, 'proxy_list', None)
    choice = _group_choice(watch, datastore, 'proxy', PROXY_GROUP_MODE_FIELD, lambda value: is_proxy_set(value, proxy_list))
    if choice:
        route['proxy'] = choice.value
        route['changed_by']['proxy'] = changed_by(choice)


class WatchConfigConflict(Exception):
    """Several groups of a watch decide the same setting (processor, fetch method, proxy or recheck time) differently."""

    def __init__(self, setting, groups, watch=None, how_to_switch_off='Switch it off ("Don\'t use")'):
        self.setting = setting
        self.groups = groups
        self.watch = watch
        names = ', '.join(f"'{group.get('title')}'" for group in groups)
        self.message = (f"Groups {names} each set the {setting} for this watch, to different ones. "
                        f"{how_to_switch_off} on all but one of them, or take the watch out of the others.")
        super().__init__(self.message)


def _url_matcher_of(group):
    # Also for a group that is not saved yet, which is its values and nothing more
    from changedetectionio.model.Tag import model as Tag
    return Tag.url_matcher(group)


def _recheck_time_value(group):
    import json
    return group_recheck_seconds(group), json.dumps(group_time_schedule_limit(group), sort_keys=True)


def _groups_applied_to(watch, groups):
    """The groups (`groups`: uuid -> group) this watch is in, then the ones that apply by their URL pattern"""
    assigned = [uuid for uuid in (watch.get('tags') or ()) if uuid in groups]
    applies = [groups[uuid] for uuid in assigned]
    watch_url = (watch.get('url') or '').lower()
    if watch_url:
        for uuid, group in groups.items():
            if uuid not in assigned:
                matcher = _url_matcher_of(group)
                if matcher and matcher(watch_url):
                    applies.append(group)
    return applies


def _conflicts_for_watch(watch, groups, proxy_list) -> Iterator[WatchConfigConflict]:
    """Every setting that several of this watch's groups (`groups`: uuid -> group) decide differently.

    Only what would really depend on the order counts: the groups that are used instead of the watch's own
    ('replace') when there are any, else the fallback ones when the watch has none of its own. Two groups that
    say the same thing are not a conflict, nor is a group that is switched off or has nothing set."""
    applies = _groups_applied_to(watch, groups)
    if len(applies) < 2:
        return

    settings = (
        ('processor', PROCESSOR_GROUP_MODE_FIELD,
         lambda group: is_processor_set(group.get('processor')), lambda group: group.get('processor'),
         watch_has_own_processor(watch.get('processor'))),
        ('fetch method', FETCH_BACKEND_GROUP_MODE_FIELD,
         lambda group: is_fetch_backend_set(group.get('fetch_backend')), lambda group: group.get('fetch_backend'),
         is_fetch_backend_set(watch.get('fetch_backend'))),
        ('proxy', PROXY_GROUP_MODE_FIELD,
         lambda group: is_proxy_set(group.get('proxy'), proxy_list), lambda group: group.get('proxy'),
         is_proxy_set(watch.get('proxy'), proxy_list)),
        ('recheck time', RECHECK_TIME_GROUP_MODE_FIELD,
         is_recheck_time_set, _recheck_time_value,
         not watch.get('time_between_check_use_default')),
    )
    for setting, mode_field, has_value, value_of, watch_has_its_own in settings:
        replacing = [g for g in applies if g.get(mode_field) == GROUP_SETTING_MODE_REPLACE and has_value(g)]
        deciding = replacing
        if not deciding and not watch_has_its_own:
            deciding = [g for g in applies if g.get(mode_field) == GROUP_SETTING_MODE_FALLBACK and has_value(g)]
        if len({value_of(g) for g in deciding}) > 1:
            yield WatchConfigConflict(setting, deciding, watch=watch)


def _processor_with_groups(watch, groups):
    """watch.processor_in_use for what is not saved yet: a watch or a group that is only its values"""
    own = watch.get('processor')
    applies = [group for group in _groups_applied_to(watch, groups) if is_processor_set(group.get('processor'))]
    for mode in (GROUP_SETTING_MODE_REPLACE, GROUP_SETTING_MODE_FALLBACK):
        if mode == GROUP_SETTING_MODE_FALLBACK and watch_has_own_processor(own):
            break
        for group in applies:
            if group.get(PROCESSOR_GROUP_MODE_FIELD) == mode:
                return group.get('processor')
    return own or DEFAULT_PROCESSOR


def _processor_settings_conflict(watch, groups) -> Iterator[WatchConfigConflict]:
    """Groups the watch is in that each replace the settings of its processor (restock & price) with different ones.
    Only for refusing a save: a check has always used the first of them (get_resolved_processor_config()), so watches
    that are like this already are still checked."""
    import json
    config_field = f"processor_config_{_processor_with_groups(watch, groups)}"
    deciding = [groups[uuid] for uuid in (watch.get('tags') or ()) if uuid in groups and groups[uuid].get('overrides_watch')]

    def settings_of(group):
        # Not set and None are the same
        config = {k: v for k, v in (group.get(config_field) or {}).items() if v is not None}
        return json.dumps(config, sort_keys=True, default=str)

    if len({settings_of(group) for group in deciding}) > 1:
        yield WatchConfigConflict('processor settings', deciding, watch=watch,
                                  how_to_switch_off='Untick "Activate for individual watches in this tag/group?"')


def _conflicts_when_saving(watch, groups, proxy_list):
    return [*_conflicts_for_watch(watch, groups, proxy_list), *_processor_settings_conflict(watch, groups)]


def _was_there_already(conflict, before):
    """The same groups, or more of them, had the watch in the same conflict before the save"""
    return any(conflict.setting == c.setting and all(any(group is g for g in c.groups) for group in conflict.groups)
               for c in before)


@hookimpl
def watch_validate(watch, datastore, values):
    """A watch is not saved into groups that decide a setting differently: by its groups, by a URL that a group's
    pattern applies to, or by leaving a setting to the groups. What was like that before the save is not refused."""
    groups = datastore.data['settings']['application'].get('tags') or {}
    if len(groups) < 2:
        return None
    proxy_list = getattr(datastore, 'proxy_list', None)
    conflicts = _conflicts_when_saving(values, groups, proxy_list)
    if conflicts and watch is not None:
        before = _conflicts_when_saving(watch, groups, proxy_list)
        conflicts = [conflict for conflict in conflicts if not _was_there_already(conflict, before)]
    return [conflict.message for conflict in conflicts]


def watch_check_conflict_proxy_request_timecheck(watch_uuid, datastore=None):
    """Raises WatchConfigConflict when this watch is in several groups that decide its processor, fetch
    method, proxy or recheck time differently. Nothing happens for a watch that is in one group or none."""
    if datastore is None:
        from changedetectionio import flask_app
        datastore = flask_app.datastore
    watch = datastore.data['watching'].get(watch_uuid)
    if not watch:
        return
    groups = datastore.data['settings']['application'].get('tags') or {}
    if len(groups) < 2:
        return
    conflict = next(_conflicts_for_watch(watch, groups, getattr(datastore, 'proxy_list', None)), None)
    if conflict:
        raise conflict


def check_group_change_for_conflicts(datastore, group_uuid, changes):
    """Before a group is saved: raises WatchConfigConflict when, with `changes` applied, the group would be one
    of several that decide a setting differently for a watch that is in it (or that its URL pattern applies to).
    group_uuid None for a group that does not exist yet. Conflicts the group is no part of are not its to refuse."""
    groups = dict(datastore.data['settings']['application'].get('tags') or {})
    candidate = {**(groups.get(group_uuid) or {}), **(changes or {})}
    replaces_processor_settings = bool(candidate.get('overrides_watch'))
    if not replaces_processor_settings and not any(candidate.get(field) in (GROUP_SETTING_MODE_FALLBACK, GROUP_SETTING_MODE_REPLACE)
                                                   for field in GROUP_MODE_FIELDS):
        return
    stored = groups.get(group_uuid)
    groups[group_uuid or '(new group)'] = candidate
    if len(groups) < 2:
        return
    proxy_list = getattr(datastore, 'proxy_list', None)
    for watch in datastore.data['watching'].values():
        conflicts = list(_conflicts_for_watch(watch, groups, proxy_list))
        # Watches can be like this from before it was refused, then the group can still be saved
        if replaces_processor_settings and not (stored and any(_processor_settings_conflict(watch, {**groups, group_uuid: stored}))):
            conflicts += _processor_settings_conflict(watch, groups)
        conflict = next((c for c in conflicts if any(group is candidate for group in c.groups)), None)
        if conflict:
            title = watch.get('title') or watch.get('url')
            conflict.message = f"Watch '{title}': {conflict.message}"
            conflict.args = (conflict.message,)
            raise conflict

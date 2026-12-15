"""Watch-list filtering — the single source of truth for "which watches match the
current view".

Shared by the watch list (the rendered table + the /uuids endpoint) and by the
bulk actions in the ui blueprint (mark-all-viewed, recheck-all) so a filtered view
and any action taken on it always operate on the SAME set. Keeping these as plain
functions (rather than duplicated per blueprint) is what stops the action buttons
from drifting away from the list's filter.
"""


def resolve_active_tag_uuid(datastore, active_tag_req):
    if not active_tag_req:
        return None
    for uuid, tag in datastore.data['settings']['application'].get('tags', {}).items():
        if active_tag_req == tag.get('title', '').lower().strip() or active_tag_req == uuid:
            return uuid
    return None


# Where the groups the list is filtered by are remembered: the session, which is a signed cookie
GROUPS_SESSION_KEY = 'watchlist_groups'
# ?tag_match=all - only the watches that are in every one of the selected groups
MATCH_ALL = 'all'
# ?tag=_none - the watches that are in no group, it takes the place of the groups and can't be combined with them
NO_GROUP = '_none'


def selected_groups(datastore, args):
    """The groups the watch list is filtered by, as (uuids, match_all).

    `?tag=` in the address decides, and is remembered (once per group, ?tag=a&tag=b for several, with
    ?tag_match=all for "in every one of them" instead of "in any of them"). An empty ?tag= is "All" and forgets
    it. Without ?tag the remembered groups apply, so the logo, a saved watch or a bulk action all come back to
    the groups that were open. ?tag=_none ("No group") is [NO_GROUP], remembered the same way.

    For the pages of the UI only: the API, RSS and MCP take what they are given and remember nothing.
    """
    from flask import session
    known = datastore.data['settings']['application'].get('tags', {})

    if 'tag' in args:
        asked = [t.lower().strip() for t in (args.getlist('tag') if hasattr(args, 'getlist') else [args.get('tag') or ''])]
        asked = [t for t in asked if t]
        uuids = []
        for t in asked:
            uuid = t if t in known else resolve_active_tag_uuid(datastore, t)
            if uuid and uuid not in uuids:
                uuids.append(uuid)
        if NO_GROUP in asked:
            uuids = [NO_GROUP]
        if asked and not uuids:
            # A group that is not there (an old bookmark): nothing to show by, nothing to forget either
            return [], False
        match_all = len(uuids) > 1 and args.get('tag_match') == MATCH_ALL
        remember = {'uuids': uuids, 'all': match_all} if uuids else None
    else:
        stored = session.get(GROUPS_SESSION_KEY) or {}
        # A group deleted since is dropped
        uuids = [u for u in stored.get('uuids', []) if u in known or u == NO_GROUP]
        match_all = len(uuids) > 1 and bool(stored.get('all'))
        remember = {'uuids': uuids, 'all': match_all} if uuids else None

    # Written only when it changed, the cookie is not sent again for nothing
    if session.get(GROUPS_SESSION_KEY) != remember:
        if remember:
            session[GROUPS_SESSION_KEY] = remember
            # As with the language: kept when the browser is closed
            session.permanent = True
        else:
            session.pop(GROUPS_SESSION_KEY, None)
    return uuids, match_all


def group_query_args(datastore, args):
    """The selected groups as arguments for url_for(), to come back to the same list."""
    uuids, match_all = selected_groups(datastore, args)
    return {'tag': uuids or None, 'tag_match': MATCH_ALL if match_all else None}


def list_filters_from_args(datastore, args):
    tag_uuids, tag_match_all = selected_groups(datastore, args)
    return {
        'with_errors': args.get('with_errors') == "1",
        'healthy': args.get('healthy') == "1",
        'unread_only': args.get('unread') == "1",
        'deals': args.get('deals') == "1",
        'processor': (args.get('processor') or '').strip(),
        # A browser id (built-in name or saved browser), see watch_matches_browser()
        'browser': (args.get('browser') or '').strip(),
        'tag_uuids': tag_uuids,
        'tag_match_all': tag_match_all,
        'search_q': args.get('q').strip().lower() if args.get('q') else False,
    }


def watch_price_change_percent(watch):
    """How much the price moved at the latest check, in percent (-18.0 is 18% cheaper). None when the watch has
    no price, or it did not move."""
    if not watch.has_restock_info:
        return None
    restock = watch['restock']
    # Defensive: restock should be a Restock, but some sources (e.g. the LLM restock fallback
    # plugin) can leave a plain dict. Normalise so .get_price_change_percent() always exists
    # and a rendering of the watchlist can't 500 over it. Lazy import avoids an import cycle.
    if not hasattr(restock, 'get_price_change_percent'):
        from changedetectionio.processors.restock_diff import Restock
        restock = Restock(restock)
    return restock.get_price_change_percent()


def watch_is_deal(watch):
    """A restock/price watch whose latest check reported a price DROP."""
    pct = watch_price_change_percent(watch)
    return pct is not None and pct < 0


def watch_matches_tag(datastore, watch, f):
    # Membership includes tags auto-applied via a Tag's url_match_pattern, not just
    # watch['tags'] (manually-assigned) — otherwise a regex-matched watch shows its
    # tag badge on the row but silently drops out of that tag's filtered/tab view.
    if not f['tag_uuids']:
        return True
    watch_tags = datastore.get_all_tags_for_watch(watch['uuid'])
    if f['tag_uuids'] == [NO_GROUP]:
        return not watch_tags
    # Several groups selected: in any of them, or (tag_match=all) in every one
    return (all if f['tag_match_all'] else any)(uuid in watch_tags for uuid in f['tag_uuids'])


def watch_matches_browser(watch, f):
    """?browser=<id> - the watches that use that browser, whichever level chose it (the watch,
    one of its groups or the system default). See model.browser_config.watch_browser_ids()."""
    if not f['browser']:
        return True
    from changedetectionio.model.browser_config import watch_browser_ids
    return f['browser'] in watch_browser_ids(watch)


def watch_in_context(datastore, watch, f):
    """Tag + processor + browser — the working set the operator is looking at."""
    if not watch_matches_tag(datastore, watch, f):
        return False
    if f['processor'] and watch.get('processor') != f['processor']:
        return False
    if not watch_matches_browser(watch, f):
        return False
    return True


def watch_passes_status(watch, f):
    """The mutually-presented status toggle (All / Unread / Deals / With errors / Healthy)."""
    if f['with_errors'] and not watch.get('last_error'):
        return False
    if f['healthy'] and watch.get('last_error'):
        return False
    if f['unread_only'] and (watch.viewed or watch.last_changed == 0):
        return False
    if f['deals'] and not watch_is_deal(watch):
        return False
    return True


def watch_passes_search(watch, f):
    search_q = f['search_q']
    if not search_q:
        return True
    if (watch.get('title') and search_q in watch.get('title').lower()) or search_q in watch.get('url', '').lower():
        return True
    if watch.get('last_error') and search_q in watch.get('last_error').lower():
        return True
    # By its UUID or any part of it, e.g. the few characters copied from a log line or an address. From five
    # characters: a shorter search that happens to be all 0-9a-f ("feed", "add") would match watches by chance.
    # (What other pages link to a watch with, too, e.g. a notification on the notification activity page.)
    if len(search_q) >= 5 and search_q in (watch.get('uuid') or '').lower():
        return True
    return False


def watch_matches_filters(datastore, watch, f):
    """The full filter the watch list applies: context + status + search."""
    return watch_in_context(datastore, watch, f) and watch_passes_status(watch, f) and watch_passes_search(watch, f)


def matching_watch_uuids(datastore, args):
    """UUIDs of every watch matching the watch-list filters in `args` (no pagination)."""
    f = list_filters_from_args(datastore, args)
    return [uuid for uuid, watch in datastore.data['watching'].items() if watch_matches_filters(datastore, watch, f)]


def watches_of_page(watches, sort_attribute, reverse, skip, per_page, jinja_env):
    """The watches that one page of the list shows, out of all the ones that match.

    In the order the page always had: by `sort_attribute` the way the template's `sort` filter does it (the same
    getter, so text is compared whatever its capitals), None for a list that already is in order, then the pinned
    ones first (Watch.is_pinned), each part still in that order.

    Only this page's rows are put in order: taking the first few of 100,000 is much less work than sorting them
    all (heapq), a page far down the list costs what the sort did.
    """
    import heapq
    from jinja2.filters import ignore_case, make_attrgetter

    pinned, others = [], []
    for watch in watches:
        (pinned if watch.is_pinned else others).append(watch)

    if not per_page:
        # No page size: everything
        skip, wanted = 0, len(watches)
    else:
        wanted = skip + per_page

    def first(part, n):
        if n <= 0:
            return []
        if sort_attribute is None:
            return part[:n]
        key = make_attrgetter(jinja_env, sort_attribute, postprocess=ignore_case)
        if n >= len(part):
            return sorted(part, key=key, reverse=reverse)
        # The same rows in the same order as sorted(...)[:n], equal ones included
        return (heapq.nlargest if reverse else heapq.nsmallest)(n, part, key=key)

    in_order = first(pinned, wanted)
    in_order += first(others, wanted - len(in_order))
    return in_order[skip:wanted]


# The query-string keys that define a watch-list view.
FILTER_KEYS = ('tag', 'tag_match', 'processor', 'browser', 'unread', 'with_errors', 'healthy', 'deals', 'q')


def filter_query_args(args):
    """The active filter params (drop blanks) — used to redirect back to the same
    filtered view after a bulk action so the operator doesn't lose their filters.
    `tag` can be there several times (several groups), so it is the list of them."""
    found = {k: args.get(k) for k in FILTER_KEYS if args.get(k)}
    if 'tag' in found and hasattr(args, 'getlist'):
        found['tag'] = [t for t in args.getlist('tag') if t]
    return found

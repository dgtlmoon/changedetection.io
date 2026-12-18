import os
import time

from flask import Blueprint, current_app, request, make_response, render_template, redirect, url_for, flash, session
from flask_paginate import Pagination, get_page_parameter
from flask_babel import gettext as _

from changedetectionio import forms
from changedetectionio import processors
from changedetectionio import worker_pool
from changedetectionio.store import ChangeDetectionStore
from changedetectionio.auth_decorator import login_optionally_required
# Shared filtering — the single source of truth, also used by the ui blueprint's
# bulk actions so a filtered view and the actions taken on it always agree.
from changedetectionio.blueprint.watchlist import filters as wl_filters
from changedetectionio.listing_scope import one_listing
from changedetectionio.blueprint.watchlist.row_context import watch_row_context
# The manifest points share_target at this page, so an Android share lands in index()
from changedetectionio.blueprint.pwa.service import is_share, pwa_preset_url

def construct_blueprint(datastore: ChangeDetectionStore, update_q, queuedWatchMetaData):
    watchlist_blueprint = Blueprint('watchlist', __name__, template_folder="templates")

    @watchlist_blueprint.route("/toggle", methods=['GET', 'POST'])
    @login_optionally_required
    def toggle():
        op = request.args.get('op')
        uuid = request.args.get('uuid')
        tag = request.args.get('tag')
        watch = datastore.data['watching'].get(uuid)

        # GET and HEAD are safe methods; only POST may change watch state.
        if request.method != 'POST':
            if op != 'pause':
                flash(_('Invalid toggle request'), 'error')
                return redirect(url_for('watchlist.index', tag=tag))
            if not watch:
                flash(_('Watch not found'), 'error')
                return redirect(url_for('watchlist.index', tag=tag))
            response = make_response(render_template('watch-toggle-bookmark.html', watch=watch, tag=tag))
            response.headers['Cache-Control'] = 'no-store'
            return response

        if not watch:
            flash(_('Watch not found'), 'error')
            return redirect(url_for('watchlist.index', tag=tag))

        if op == 'pause':
            watch.toggle_pause()
        elif op == 'mute':
            watch.toggle_mute()
        elif op == 'pin':
            watch.toggle_pin()
        watch.commit()

        # Each watch row has id="<uuid>", so the anchor brings the browser back to the
        # row that was toggled instead of the top of a long list
        return redirect(url_for('watchlist.index', tag=tag, _anchor=uuid))

    @watchlist_blueprint.route("/", methods=['GET'])
    @login_optionally_required
    @one_listing()
    def index():
        # Redirect for the old rss path which used the /?rss=true, by the group in its own address only
        if request.args.get('rss'):
            return redirect(url_for('rss.feed', tag=wl_filters.resolve_active_tag_uuid(datastore, request.args.get('tag', '').lower().strip())))

        # The groups the list is filtered by: from ?tag=, or the ones remembered from last time
        active_tag_uuids, tag_match_all = wl_filters.selected_groups(datastore, request.args)
        all_tags = datastore.data['settings']['application'].get('tags', {})
        active_tags = [all_tags[uuid] for uuid in active_tag_uuids if uuid in all_tags]
        # What takes one group (a row's links, the RSS feed, searching in a group) has it when one is selected.
        # With several the links carry none and come back to the remembered groups.
        active_tag = active_tags[0] if len(active_tags) == 1 else None
        active_tag_uuid = active_tag_uuids[0] if active_tag else None

        # Sort by last_changed and add the uuid which is usually the key..
        sorted_watches = []
        active_processor = request.args.get('processor', '').strip()
        # Toolbar facet counts are tallied over the tag/processor/search context but
        # independently of the active status toggle, so the .seg numbers stay stable
        # as you switch between All / Unread / Deals / With errors / Healthy.
        errored_count = 0
        healthy_count = 0
        deals_count = 0
        unread_count = 0
        processor_counts = {}
        browser_counts = {}
        list_filters = wl_filters.list_filters_from_args(datastore, request.args)
        for uuid, watch in datastore.data['watching'].items():
            # The processor facet is counted over the tag/search base (ignoring the
            # selected processor) so every detected processor shows up and you can
            # switch between them.
            if not wl_filters.watch_matches_tag(datastore, watch, list_filters):
                continue
            if not wl_filters.watch_passes_search(watch, list_filters):
                continue
            proc = watch.get('processor')
            if proc:
                processor_counts[proc] = processor_counts.get(proc, 0) + 1

            # Narrow to the selected processor for the remaining facets + the list.
            if list_filters['processor'] and proc != list_filters['processor']:
                continue
            # The browser facet, counted the same way: over everything but the selected browser
            browser = wl_filters.watch_browser(datastore, watch)
            browser_counts[browser] = browser_counts.get(browser, 0) + 1
            if list_filters['browser'] and browser != list_filters['browser']:
                continue
            if watch.get('last_error'):
                errored_count += 1
            else:
                healthy_count += 1
            if wl_filters.watch_is_deal(watch):
                deals_count += 1
            # Unread = changed and not yet viewed — same test the 'unread' status
            # filter uses, so this count matches what clicking Unread shows.
            if not (watch.viewed or watch.last_changed == 0):
                unread_count += 1
            if wl_filters.watch_passes_status(watch, list_filters):
                sorted_watches.append(watch)

        # "Deals" is by how much the price fell, the biggest discount first. A column that was clicked (?sort=)
        # still decides, the column last sorted by (the cookie) does not: that is not what Deals was opened for.
        sorted_by_discount = list_filters['deals'] and not request.args.get('sort')
        if sorted_by_discount:
            sorted_watches.sort(key=lambda w: wl_filters.watch_price_change_percent(w) or 0)

        form = forms.quickWatchForm(request.form)

        # A share from the Android share sheet lands here (see pwa_preset_url). Prefill only -
        # the operator still picks a mode and presses Watch.
        if not form.url.data and is_share(request.args):
            form.url.data = pwa_preset_url(request.args)
            if not form.url.data:
                # Sharing a photo, or a note with no link in it, otherwise just opens an
                # ordinary-looking empty page and leaves the user wondering. Gated on
                # is_share so tapping the home screen icon (same URL, no params) says nothing.
                flash(_('Nothing shareable was found - no web page link in what you shared.'), 'notice')

        page = request.args.get(get_page_parameter(), type=int, default=1)
        total_count = len(sorted_watches)
        sort_attribute = request.args.get('sort') if request.args.get('sort') else request.cookies.get('sort')
        sort_order = request.args.get('order') if request.args.get('order') else request.cookies.get('order')

        pagination = Pagination(page=page,
                                total=total_count,
                                per_page=datastore.data['settings']['application'].get('pager_size', 50),
                                css_framework="semantic",
                                display_msg=_('displaying <b>{start} - {end}</b> {record_name} in total <b>{total}</b>'),
                                record_name=_('records'))

        # Only the rows of this page go to the template, in the order of the whole list.
        # The "Web page" column (sort=label) is sorted by what it shows, Watch.list_label
        sort_by = sort_attribute or 'last_changed'
        page_watches = wl_filters.watches_of_page(
            sorted_watches,
            sort_attribute=None if sorted_by_discount else ('list_label' if sort_by == 'label' else sort_by),
            reverse=(sort_order or 'asc') == 'asc',
            skip=pagination.skip,
            per_page=pagination.per_page,
            jinja_env=current_app.jinja_env)

        # By name whatever its capitals: "apple" before "Zebra"
        sorted_tags = sorted(datastore.data['settings']['application'].get('tags').items(), key=lambda x: (x[1].get('title') or '').casefold())

        from changedetectionio import content_fetchers
        available_fetchers = content_fetchers.available_fetchers()
        # The browsers in use, by the name they have on a watch's "Fetch Method": [(name, label, count)]
        fetcher_labels = {name: str(label) for name, label in available_fetchers}
        fetcher_labels.update({name: str(label) for name, label in datastore.extra_browsers})
        browser_choices = sorted(((name, fetcher_labels.get(name, name), count) for name, count in browser_counts.items() if name),
                                 key=lambda c: c[1].casefold())

        from changedetectionio.llm.evaluator import get_llm_config as _get_llm_config
        from changedetectionio.llm.ui_strings import LLM_INTENT_WATCH_PLACEHOLDER
        llm_configured = bool(_get_llm_config(datastore))

        # Everything the row markup itself needs comes from here, shared with the Socket.IO
        # row push so a live-updated row can't drift from the server-rendered one.
        row_ctx = watch_row_context(datastore,
                                    active_tag_uuid=active_tag_uuid,
                                    active_processor=active_processor,
                                    queued_uuids=update_q.get_queued_uuids())

        output = render_template(
            "watch-overview.html",
            # The whole list is the home page, a group's list says which group
            extra_title=f" - {_('Group: %(name)s', name=', '.join(t.get('title', '') for t in active_tags))}" if active_tags else '',
            **row_ctx,
            active_tag=active_tag,
            active_tag_uuids=active_tag_uuids,
            # A new watch starts in the groups that are open
            active_tag_titles=', '.join(t.get('title', '') for t in active_tags),
            tag_match_all=tag_match_all,
            no_group=wl_filters.NO_GROUP,
            checking_now_size=len(worker_pool.get_running_uuids()),
            app_rss_token=datastore.data['settings']['application'].get('rss_access_token'),
            errored_count=errored_count,
            healthy_count=healthy_count,
            deals_count=deals_count,
            unread_count=unread_count,
            processor_counts=processor_counts,
            browser_choices=browser_choices,
            active_browser=list_filters['browser'],
            # body classes for app-wide state; realtime.js keeps these in sync live
            # (has-any-unviewed reveals the "Mark all viewed" button - see _watch_table.scss)
            extra_classes=' '.join(filter(None, ['has-queue' if not update_q.empty() else '',
                                                 'llm-configured' if llm_configured else '',
                                                 'has-any-unviewed' if datastore.unread_changes_count else ''])),
            form=form,
            # The chips field of the "Group" action's modal
            group_action_form=forms.WatchListGroupForm(),
            generate_tag_colors=processors.generate_processor_badge_colors,
            wcag_text_color=processors.wcag_text_color,
            guid=datastore.data['app_guid'],
            available_fetchers=available_fetchers,
            #header=_("todo - tag name etc"),
            hosted_sticky=os.getenv("SALTED_PASS", False) == False,
            now_time_server=round(time.time()),
            pagination=pagination,
            processor_badge_css=processors.get_processor_badge_css(),
            queue_size=update_q.qsize(),
            # Active view filters (tag/processor/q/unread/...) so links (e.g. column sorting)
            # can re-apply them and not drop the operator's current filtered view.
            active_filters=wl_filters.filter_query_args(request.args),
            search_q=request.args.get('q', '').strip(),
            sorted_by_discount=sorted_by_discount,
            sort_attribute=sort_attribute,
            sort_order=sort_order,
            tags=sorted_tags,
            unread_changes_count=datastore.unread_changes_count,
            watches=page_watches,
            llm_configured=llm_configured,
            llm_intent_watch_placeholder=LLM_INTENT_WATCH_PLACEHOLDER,
        )

        # Return freed template-building memory to the OS immediately.
        # render_template allocates ~20MB of intermediate strings that are freed on return,
        # but glibc keeps those pages mapped in its arenas as RSS. malloc_trim() forces
        # glibc to release them, preventing RSS growth from concurrent Chrome connections.
        try:
            import ctypes
            ctypes.CDLL('libc.so.6').malloc_trim(0)
        except Exception:
            pass

        if session.get('share-link'):
            del (session['share-link'])

        resp = make_response(output)

        # The template can run on cookie or url query info
        if request.args.get('sort'):
            resp.set_cookie('sort', request.args.get('sort'))
        if request.args.get('order'):
            resp.set_cookie('order', request.args.get('order'))

        return resp

    @watchlist_blueprint.route("/uuids", methods=['GET'])
    @login_optionally_required
    @one_listing()
    def uuids():
        """All watch UUIDs matching the current filter (tag/search/status/processor).

        Backs the client "select all matching" feature: the watchlist page only
        renders one page of rows, so to select across pages the browser fetches the
        full matching id list from here and holds it in its selection store.
        """
        from flask import jsonify
        return jsonify({'uuids': wl_filters.matching_watch_uuids(datastore, request.args)})

    return watchlist_blueprint
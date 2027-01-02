import time
import threading
from blinker import signal
from flask import Blueprint, request, redirect, url_for, flash, render_template, session, current_app, abort
from flask_babel import gettext, ngettext
from loguru import logger

from changedetectionio.store import ChangeDetectionStore
from changedetectionio.pluggy_interface import set_watch_last_viewed
from changedetectionio.blueprint.ui.edit import construct_blueprint as construct_edit_blueprint
from changedetectionio.blueprint.ui.notification import construct_blueprint as construct_notification_blueprint
from changedetectionio.blueprint.ui.views import construct_blueprint as construct_views_blueprint
from changedetectionio.blueprint.ui.queue import construct_blueprint as construct_queue_blueprint
from changedetectionio.blueprint.ui import diff, preview, browser_config

def _handle_operations(op, uuids, datastore, worker_pool, update_q, queuedWatchMetaData, watch_check_update, extra_data=None, emit_flash=True):
    """Apply a bulk operation to the given watch uuids.

    Returns a {'message': str, 'type': 'success'|'error'} result describing the outcome so callers
    (e.g. the socket.io handler) can surface server-driven feedback. When emit_flash is True the same
    message is also flashed for the classic form-POST + redirect path.
    """
    from flask import flash

    # Result feedback - 'success' unless a branch overrides it (e.g. invalid input)
    result_message = None
    result_type = 'success'

    if op == 'delete':
        for uuid in uuids:
            if datastore.data['watching'].get(uuid):
                datastore.delete(uuid)
        result_message = gettext("{} watches deleted").format(len(uuids))

    elif op == 'pause':
        for uuid in uuids:
            if datastore.data['watching'].get(uuid):
                datastore.data['watching'][uuid]['paused'] = True
                datastore.data['watching'][uuid].commit()
        result_message = gettext("{} watches paused").format(len(uuids))

    elif op == 'unpause':
        for uuid in uuids:
            if datastore.data['watching'].get(uuid):
                datastore.data['watching'][uuid.strip()]['paused'] = False
                datastore.data['watching'][uuid].commit()
        result_message = gettext("{} watches unpaused").format(len(uuids))

    elif (op == 'mark-viewed'):
        for uuid in uuids:
            if datastore.data['watching'].get(uuid):
                set_watch_last_viewed(datastore, uuid, time.time(), source='mark_viewed')
        result_message = gettext("{} watches updated").format(len(uuids))

    elif (op == 'mark-unviewed'):
        # Re #4382 - wind last_viewed back to the second-newest snapshot, so the row is unviewed
        # again and [diff] still opens on the latest change (see get_from_version_based_on_last_viewed).
        # With fewer than two snapshots there is no change to un-view, so those are skipped.
        updated = 0
        for uuid in uuids:
            watch = datastore.data['watching'].get(uuid)
            if watch and watch.history_n >= 2:
                sorted_keys = sorted(watch.history.keys(), key=lambda x: int(x))
                set_watch_last_viewed(datastore, uuid, sorted_keys[-2], source='mark_unviewed')
                updated += 1
        result_message = gettext("{} watches updated").format(updated)

    elif op in ('pin', 'unpin'):
        changed = 0
        for uuid in uuids:
            watch = datastore.data['watching'].get(uuid)
            # toggle_pin: only a pinned watch carries the key
            if watch and bool(watch.get('pinned')) != (op == 'pin'):
                watch.toggle_pin()
                watch.commit()
                changed += 1
        result_message = (gettext("{} watches pinned") if op == 'pin' else gettext("{} watches unpinned")).format(changed)

    elif (op == 'mute'):
        for uuid in uuids:
            if datastore.data['watching'].get(uuid):
                datastore.data['watching'][uuid]['notification_muted'] = True
                datastore.data['watching'][uuid].commit()
        result_message = gettext("{} watches muted").format(len(uuids))

    elif (op == 'unmute'):
        for uuid in uuids:
            if datastore.data['watching'].get(uuid):
                datastore.data['watching'][uuid]['notification_muted'] = False
                datastore.data['watching'][uuid].commit()
        result_message = gettext("{} watches un-muted").format(len(uuids))

    elif (op == 'recheck'):
        # Skip what is already queued or being checked, and anything selected twice
        already_waiting = set(update_q.get_queued_uuids()) | set(worker_pool.get_running_uuids())
        watching = datastore.data['watching']
        to_queue = [uuid for uuid in dict.fromkeys(uuids) if uuid not in already_waiting and uuid in watching]
        # One batch, so a selection of any size is queued (and reported back) straight away
        queued_count = update_q.put_many(queuedWatchMetaData.PrioritizedItem(priority=1, item={'uuid': uuid}) for uuid in to_queue)
        result_message = gettext("{} watches queued for rechecking").format(queued_count)

    elif (op == 'clear-errors'):
        for uuid in uuids:
            if datastore.data['watching'].get(uuid):
                datastore.data['watching'][uuid]["last_error"] = False
                datastore.data['watching'][uuid]["last_notification_error"] = False
                datastore.data['watching'][uuid].commit()
        result_message = gettext("{} watches errors cleared").format(len(uuids))

    elif (op == 'clear-history'):
        for uuid in uuids:
            if datastore.data['watching'].get(uuid):
                datastore.clear_watch_history(uuid)
        result_message = gettext("{} watches cleared/reset.").format(len(uuids))

    elif (op == 'notification-default'):
        from changedetectionio.notification import (
            USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH
        )
        for uuid in uuids:
            if datastore.data['watching'].get(uuid):
                datastore.data['watching'][uuid]['notification_title'] = None
                datastore.data['watching'][uuid]['notification_body'] = None
                datastore.data['watching'][uuid]['notification_urls'] = []
                datastore.data['watching'][uuid]['notification_format'] = USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH
                datastore.data['watching'][uuid].commit()
        result_message = gettext("{} watches set to use default notification settings").format(len(uuids))

    elif (op == 'set-fetch-backend'):
        # extra_data = the chosen "Browser": 'system', a built-in engine name, or a saved
        # browser-config id - the same set as the edit picker.
        from changedetectionio.model.browser_config import is_valid_browser_selector
        if is_valid_browser_selector(extra_data, datastore, allow_empty=False):
            for uuid in uuids:
                if datastore.data['watching'].get(uuid):
                    datastore.data['watching'][uuid]['fetch_backend'] = extra_data
                    datastore.data['watching'][uuid].commit()
            result_message = gettext("Browser / fetch method updated on {} watches").format(len(uuids))
        else:
            result_message = gettext("Invalid browser / fetch method selected")
            result_type = 'error'

    elif (op == 'set-proxy'):
        # extra_data = proxy key; '' means the system default proxy
        valid = [''] + (list(datastore.proxy_list.keys()) if datastore.proxy_list else [])
        if (extra_data or '') in valid:
            for uuid in uuids:
                if datastore.data['watching'].get(uuid):
                    datastore.data['watching'][uuid]['proxy'] = (extra_data or '')
                    datastore.data['watching'][uuid].commit()
            result_message = gettext("Proxy updated on {} watches").format(len(uuids))
        else:
            result_message = gettext("Invalid proxy selected")
            result_type = 'error'

    elif op in ('assign-tag', 'assign-tag-replace'):
        # One or more group names, comma separated like the "Group tag" field of a watch. A name that is not
        # a group yet becomes one.
        tag_uuids = []
        for title in datastore.group_names_in(extra_data):
            tag_uuid = datastore.add_tag(title=title)
            if tag_uuid and tag_uuid not in tag_uuids:
                tag_uuids.append(tag_uuid)

        if tag_uuids:
            for uuid in uuids:
                watch = datastore.data['watching'].get(uuid)
                if not watch:
                    continue
                # Bug in old versions caused by bad edit page/tag handler
                if isinstance(watch['tags'], str):
                    watch['tags'] = []
                if op == 'assign-tag-replace':
                    # "Also remove any existing group assigned": only the groups named, in the order given.
                    # (Never reached without a name, so this cannot be used to take every group off by accident.)
                    if watch['tags'] != tag_uuids:
                        watch['tags'] = list(tag_uuids)
                        watch.commit()
                    continue
                # A watch that is already in the group is left as it is
                to_add = [tag_uuid for tag_uuid in tag_uuids if tag_uuid not in watch['tags']]
                if to_add:
                    watch['tags'].extend(to_add)
                    watch.commit()
            result_message = gettext("{} watches were tagged").format(len(uuids))
        else:
            # Used to say "N watches were tagged" here although nothing was done
            result_message = gettext("No group name given")
            result_type = 'error'

    # One signal for the whole selection, not one per watch. The recheck's batch put has already sent it.
    if uuids and op != 'recheck':
        signal('watches_changed').send(uuids=uuids)

    # Classic form-POST path flashes (shown after the redirect); the socket path uses the returned value
    if result_message and emit_flash:
        if result_type == 'error':
            flash(result_message, 'error')
        else:
            flash(result_message)

    return {'message': result_message, 'type': result_type} if result_message else None

def construct_blueprint(datastore: ChangeDetectionStore, update_q, worker_pool, queuedWatchMetaData, watch_check_update):
    ui_blueprint = Blueprint('ui', __name__, template_folder="templates")
    
    # Register the edit blueprint
    edit_blueprint = construct_edit_blueprint(datastore, update_q, queuedWatchMetaData)
    ui_blueprint.register_blueprint(edit_blueprint)
    
    # Register the notification blueprint
    notification_blueprint = construct_notification_blueprint(datastore)
    ui_blueprint.register_blueprint(notification_blueprint)
    
    # Register the views blueprint
    views_blueprint = construct_views_blueprint(datastore, update_q, queuedWatchMetaData, watch_check_update)
    ui_blueprint.register_blueprint(views_blueprint)

    # Register diff and preview blueprints
    diff_blueprint = diff.construct_blueprint(datastore)
    ui_blueprint.register_blueprint(diff_blueprint)

    preview_blueprint = preview.construct_blueprint(datastore)
    ui_blueprint.register_blueprint(preview_blueprint)

    queue_blueprint = construct_queue_blueprint(datastore, update_q)
    ui_blueprint.register_blueprint(queue_blueprint)

    # Register the browser configs ("Browsers") blueprint
    browser_config_blueprint = browser_config.construct_blueprint(datastore)
    ui_blueprint.register_blueprint(browser_config_blueprint)

    # Import the login decorator
    from changedetectionio.auth_decorator import login_optionally_required

    @ui_blueprint.route("/clear_history/<uuid_str:uuid>", methods=['POST'])
    @login_optionally_required
    def clear_watch_history(uuid):
        try:
            datastore.clear_watch_history(uuid)
        except KeyError:
            flash(gettext('Watch not found'), 'error')
        else:
            flash(gettext("Cleared snapshot history for watch {}").format(uuid))
        return redirect(url_for('watchlist.index'))

    @ui_blueprint.route("/clear_history", methods=['GET', 'POST'])
    @login_optionally_required
    def clear_all_history():
        if request.method == 'POST':
            confirmtext = request.form.get('confirmtext', '')

            if confirmtext.strip().lower() == gettext('clear').strip().lower():
                # Run in background thread to avoid blocking
                def clear_history_background():
                    # Capture UUIDs first to avoid race conditions
                    watch_uuids = list(datastore.data['watching'].keys())
                    logger.info(f"Background: Clearing history for {len(watch_uuids)} watches")

                    for uuid in watch_uuids:
                        try:
                            datastore.clear_watch_history(uuid)
                        except Exception as e:
                            logger.error(f"Error clearing history for watch {uuid}: {e}")

                    logger.info("Background: Completed clearing history")

                # Start daemon thread
                threading.Thread(target=clear_history_background, daemon=True).start()

                flash(gettext("History clearing started in background"))
            else:
                flash(gettext('Incorrect confirmation text.'), 'error')

            return redirect(url_for('watchlist.index'))

        output = render_template("clear_all_history.html", extra_title=f" - {gettext('Clear Histories')}")
        return output

    # Clear all statuses, so we do not see the 'unviewed' class
    @ui_blueprint.route("/form/mark-all-viewed", methods=['POST'])
    @login_optionally_required
    def mark_all_viewed():
        # Save the current newest history as the most recently viewed. Operate on
        # the SAME set the watch list is currently showing (tag/processor/status/
        # search) — via the shared filter — so a filtered "Mark all viewed" only
        # touches what's in view, not every watch.
        from changedetectionio.blueprint.watchlist import filters as wl_filters
        list_filters = wl_filters.list_filters_from_args(datastore, request.args)
        now = int(time.time())

        # Runs SYNCHRONOUSLY, and must stay that way. Re #4021: this used to hand the work to a
        # background thread and redirect immediately, so the watch list re-rendered from a
        # datastore that was still being marked and showed rows as unviewed until a manual
        # refresh. The realtime events that would have corrected it were emitted while the
        # browser was mid-navigation with no socket connected, so they went nowhere.
        # It is cheap enough to do inline: the per-watch signal is suppressed below (that was
        # the actual cost, not the disk write, which measures ~0.05ms per watch).
        marked_count = 0
        try:
            for watch_uuid, watch in datastore.data['watching'].items():
                if not wl_filters.watch_matches_filters(datastore, watch, list_filters):
                    continue

                set_watch_last_viewed(datastore, watch_uuid, now, source='mark_all_viewed', send_signal=False)
                marked_count += 1

            logger.info(f"Marking complete: {marked_count} watches marked as viewed")
        except Exception as e:
            logger.error(f"Error marking as viewed: {e}")

        # One summary event instead of one per watch, so other open tabs refresh their counters.
        # This page doesn't need it - the redirect below re-renders it from the marked datastore.
        if marked_count:
            general_stats_update = signal('general_stats_update')
            if general_stats_update:
                general_stats_update.send()

        return redirect(url_for('watchlist.index', **wl_filters.filter_query_args(request.args)))

    @ui_blueprint.route("/delete", methods=['POST'])
    @login_optionally_required
    def form_delete():
        uuid = request.args.get('uuid')
        # More for testing, possible to return the first/only
        if uuid == 'first':
            uuid = list(datastore.data['watching'].keys()).pop()

        if uuid != 'all' and not uuid in datastore.data['watching'].keys():
            flash(gettext('The watch by UUID {} does not exist.').format(uuid), 'error')
            return redirect(url_for('watchlist.index'))

        datastore.delete(uuid)
        flash(gettext('Deleted.'))

        return redirect(url_for('watchlist.index'))

    @ui_blueprint.route("/clone", methods=['POST'])
    @login_optionally_required
    def form_clone():
        uuid = request.args.get('uuid')

        if uuid == 'first':
            uuid = list(datastore.data['watching'].keys()).pop()

        new_uuid = datastore.clone(uuid)
        if not new_uuid:
            # Refused (e.g. PAGE_WATCH_LIMIT) - the reason is already flashed
            return redirect(url_for('watchlist.index'))

        if not datastore.data['watching'].get(uuid).get('paused'):
            worker_pool.queue_item_async_safe(update_q, queuedWatchMetaData.PrioritizedItem(priority=5, item={'uuid': new_uuid}))

        flash(gettext('Cloned, you are editing the new watch.'))

        return redirect(url_for("ui.ui_edit.edit_page", uuid=new_uuid))

    @ui_blueprint.route("/checknow", methods=['POST'])
    @login_optionally_required
    def form_watch_checknow():
        # Forced recheck will skip the 'skip if content is the same' rule (, 'reprocess_existing_data': True})))
        from changedetectionio.blueprint.watchlist import filters as wl_filters
        uuid = request.args.get('uuid')

        if uuid:
            # Single watch - check if already queued or running
            if worker_pool.is_watch_running(uuid) or uuid in update_q.get_queued_uuids():
                flash(gettext("Watch is already queued or being checked."))
            else:
                worker_pool.queue_item_async_safe(update_q, queuedWatchMetaData.PrioritizedItem(priority=1, item={'uuid': uuid}))
                flash(ngettext("Queued %(count)s watch for rechecking", "Queued %(count)s watches for rechecking", 1, count=1) + gettext("."))
        else:
            # Multiple watches - operate on the SAME set the watch list is showing
            # (tag/processor/status/search) via the shared filter, skipping paused.
            list_filters = wl_filters.list_filters_from_args(datastore, request.args)
            watches_to_queue = []
            # Paused watches in the same set are left alone, and counted so the message can say so
            paused_count = 0
            for k in sorted(datastore.data['watching'].items(), key=lambda item: item[1].get('last_checked', 0)):
                watch_uuid = k[0]
                watch = k[1]
                if watch_uuid and wl_filters.watch_matches_filters(datastore, watch, list_filters):
                    if watch['paused']:
                        paused_count += 1
                    else:
                        watches_to_queue.append(watch_uuid)

            paused_note = ''
            if paused_count:
                paused_note = ' ' + ngettext(
                    "%(count)s paused watch was not queued.",
                    "%(count)s paused watches were not queued.",
                    paused_count, count=paused_count)

            # If less than 20 watches, queue synchronously for immediate feedback
            if len(watches_to_queue) < 20:
                # Get already queued/running UUIDs once (efficient)
                queued_uuids = set(update_q.get_queued_uuids())
                running_uuids = set(worker_pool.get_running_uuids())

                # Filter out watches that are already queued or running
                watches_to_queue_filtered = []
                for watch_uuid in watches_to_queue:
                    if watch_uuid not in queued_uuids and watch_uuid not in running_uuids:
                        watches_to_queue_filtered.append(watch_uuid)

                # Queue only the filtered watches
                for watch_uuid in watches_to_queue_filtered:
                    worker_pool.queue_item_async_safe(update_q, queuedWatchMetaData.PrioritizedItem(priority=1, item={'uuid': watch_uuid}))

                # Provide feedback about skipped watches
                skipped_count = len(watches_to_queue) - len(watches_to_queue_filtered)
                queued_count = len(watches_to_queue_filtered)
                msg = ngettext(
                    "Queued %(count)s watch for rechecking",
                    "Queued %(count)s watches for rechecking",
                    queued_count, count=queued_count)
                if skipped_count > 0:
                    msg += gettext(" (%(skipped_count)s already queued or running)",
                                   skipped_count=skipped_count)
                # TRANSLATORS: sentence-final full stop
                msg += gettext(".")
                flash(msg + paused_note)
            else:
                # 20+ watches - queue in background thread to avoid blocking HTTP response
                # Capture queued/running state before background thread
                queued_uuids = set(update_q.get_queued_uuids())
                running_uuids = set(worker_pool.get_running_uuids())

                def queue_watches_background():
                    """Background thread to queue watches - discarded after completion."""
                    try:
                        # Skip anything already queued or running (state captured at start)
                        to_queue = [u for u in watches_to_queue if u not in queued_uuids and u not in running_uuids]
                        skipped_count = len(watches_to_queue) - len(to_queue)
                        queued_count = update_q.put_many(queuedWatchMetaData.PrioritizedItem(priority=1, item={'uuid': u}) for u in to_queue)

                        logger.info(f"Background queueing complete: {queued_count} watches queued, {skipped_count} skipped (already queued/running)")
                    except Exception as e:
                        logger.error(f"Error in background queueing: {e}")

                # Start background thread and return immediately
                thread = threading.Thread(target=queue_watches_background, daemon=True, name="QueueWatches-Background")
                thread.start()

                # Return immediately with approximate message
                flash(gettext("Queueing watches for rechecking in background...") + paused_note)

        return redirect(url_for('watchlist.index', **wl_filters.filter_query_args(request.args)))

    @ui_blueprint.route("/form/export-selected-watches", methods=['POST'])
    @login_optionally_required
    def export_selected_watches():
        from changedetectionio.blueprint.watchlist.export import selected_watches_csv

        uuids = list(dict.fromkeys(u.strip() for u in request.form.getlist('uuids') if u.strip()))
        if not uuids:
            abort(400)
        return selected_watches_csv(datastore, uuids)

    @ui_blueprint.route("/form/checkbox-operations", methods=['POST'])
    @login_optionally_required
    def form_watch_list_checkbox_operations():
        op = request.form['op']
        uuids = [u.strip() for u in request.form.getlist('uuids') if u]
        extra_data = request.form.get('op_extradata', '').strip()
        _handle_operations(
            datastore=datastore,
            extra_data=extra_data,
            queuedWatchMetaData=queuedWatchMetaData,
            uuids=uuids,
            worker_pool=worker_pool,
            update_q=update_q,
            watch_check_update=watch_check_update,
            op=op,
        )

        return redirect(url_for('watchlist.index'))

    @ui_blueprint.route("/share-url/<uuid_str:uuid>", methods=['POST'])
    @login_optionally_required
    def form_share_put_watch(uuid):
        if not datastore.data['settings']['application']['ui'].get('use_share_watch'):
            abort(403, description="Access denied")

        """Given a watch UUID, upload the info and return a share-link
           the share-link can be imported/added"""
        import requests
        import json
        from copy import deepcopy


        # copy it to memory as trim off what we dont need (history)
        watch = deepcopy(datastore.data['watching'].get(uuid))
        # For older versions that are not a @property
        if (watch.get('history')):
            del (watch['history'])

        # for safety/privacy
        for k in list(watch.keys()):
            if k.startswith('notification_'):
                del watch[k]

        for r in['uuid', 'last_checked', 'last_changed']:
            if watch.get(r):
                del (watch[r])

        # Add the global stuff which may have an impact
        watch['ignore_text'] += datastore.data['settings']['application']['global_ignore_text']
        watch['subtractive_selectors'] += datastore.data['settings']['application']['global_subtractive_selectors']

        watch_json = json.dumps(watch)

        try:
            r = requests.request(method="POST",
                                 data={'watch': watch_json},
                                 url="https://changedetection.io/share/share",
                                 headers={'App-Guid': datastore.data['app_guid']})
            res = r.json()

            # Add to the flask session
            session['share-link'] = f"https://changedetection.io/share/{res['share_key']}"


        except Exception as e:
            logger.error(f"Error sharing -{str(e)}")
            flash(gettext("Could not share, something went wrong while communicating with the share server - {}").format(str(e)), 'error')

        return redirect(url_for('watchlist.index'))

    @ui_blueprint.route("/language/auto-detect", methods=['POST'])
    def delete_locale_language_session_var_if_it_exists():
        """Clear the session locale preference to auto-detect from browser Accept-Language header"""
        if 'locale' in session:
            session.pop('locale', None)
            # Refresh Flask-Babel to clear cached locale
            from flask_babel import refresh
            refresh()
            flash(gettext("Language set to auto-detect from browser"))

        # Check if there's a redirect parameter to return to the same page
        redirect_url = request.args.get('redirect')

        # If redirect is provided and safe, use it
        from changedetectionio.is_safe_url import is_safe_url
        if redirect_url and is_safe_url(redirect_url, current_app):
            return redirect(redirect_url)

        # Otherwise redirect to watchlist
        return redirect(url_for('watchlist.index'))

    return ui_blueprint

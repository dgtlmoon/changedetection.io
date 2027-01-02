import asyncio
import os
import threading

from flask import Blueprint, render_template, request, jsonify, flash, redirect, url_for
from flask_babel import gettext
from loguru import logger

from changedetectionio import forms, strtobool
from changedetectionio.auth_decorator import login_optionally_required
from changedetectionio.blueprint import plaintext_response
from . import browser_config
from changedetectionio.store import ChangeDetectionStore
from changedetectionio.validate_url import is_fetch_url_allowed


def _run_coro_blocking(coro):
    """Run an async coroutine to completion from a sync Flask handler, on its own event loop in a
    dedicated thread. Content fetchers (Playwright etc.) manage their own async lifecycle inside
    run(); giving them a fresh isolated loop keeps them off the request thread and avoids clashing
    with any existing loop - the same "own loop per thread" model the async workers use."""
    box = {}

    def _runner():
        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            box['value'] = loop.run_until_complete(coro)
        except BaseException as e:  # noqa: BLE001 - re-raised on the caller's thread below
            box['error'] = e
        finally:
            loop.close()

    t = threading.Thread(target=_runner, name='AddWatchSnapshotFetch', daemon=True)
    t.start()
    t.join()
    if 'error' in box:
        raise box['error']
    return box['value']


def construct_blueprint(datastore: ChangeDetectionStore):
    add_watch_ui_blueprint = Blueprint('add_watch_ui', __name__, template_folder="templates", static_folder="static")

    @add_watch_ui_blueprint.route("/", methods=['GET'])
    @login_optionally_required
    def add_watch_ui_index(form=None):
        # form: a quickWatchForm that could not be saved, to show again (form_quick_watch_add)
        from changedetectionio.llm.evaluator import get_llm_config as _get_llm_config
        from changedetectionio.llm.ui_strings import LLM_INTENT_WATCH_PLACEHOLDER

        # Same gate that hides the sidebar link (sidebar-nav.html): with no browser that can
        # render a preview there is nothing for the visual selector to work on, so bounce
        # direct navigation rather than serving a page whose only outcome is an error.
        if not browser_config.has_visual_browser(datastore):
            flash(gettext("Adding a watch with a browser needs an interactive browser "
                          "(screenshots + element data) - none is configured."), 'error')
            return redirect(url_for('watchlist.index'))

        form_shown_again = form is not None
        if not form_shown_again:
            form = forms.quickWatchForm(None)
        # This page drives the live visual selector, so only offer processors that support it.
        # (The watch-list "add" form uses the same field unfiltered.)
        from changedetectionio import processors
        form.processor.choices = processors.available_processors(processor_filter={'supports_visual_selector': True})

        llm_configured = bool(_get_llm_config(datastore))

        # Start on the browser the live preview would actually use
        if not form.fetch_backend.data:
            form.fetch_backend.data = browser_config.default_visual_browser(datastore)

        # Opened from inside a group on the watch list (?tag=<uuid>, or the groups remembered from it),
        # start with those groups filled in
        from changedetectionio.blueprint.watchlist import filters as wl_filters
        all_tags = datastore.data['settings']['application'].get('tags', {})
        active_tag_title = ', '.join(all_tags[uuid].get('title', '') for uuid in wl_filters.selected_groups(datastore, request.args)[0] if uuid in all_tags)

        return render_template(
            "add-watch-ui.html",
            extra_title=f" - {gettext('Add watch')}",
            browser_backend_disabled=strtobool(os.getenv('ADD_WATCH_UI_BROWSER_BACKEND_DISABLED', 'False')),
            active_tag_title=form.tags.data if form_shown_again else active_tag_title,
            form_shown_again=form_shown_again,
            form=form,
            llm_configured=llm_configured,
            llm_intent_watch_placeholder=LLM_INTENT_WATCH_PLACEHOLDER,
        )

    @add_watch_ui_blueprint.route("/snapshot", methods=['POST'])
    @login_optionally_required
    def add_watch_ui_snapshot():
        """One-shot live fetch of an arbitrary URL for the Add Watch visual selector.

        Drives the SAME content fetcher a real watch check uses (no persisted watch needed): we
        instantiate the resolved browser engine, inject the selected browser config, run it, and
        read back its screenshot + xpath element data + rendered HTML. Element selection then
        happens client-side on that data, exactly like the watch Edit page's visual selector.

        Using the content fetcher directly (rather than the Browser Steps live machinery) means the
        preview applies the FULL browser profile - viewport / locale / timezone / browser_type /
        User-Agent - and matches exactly what a saved watch will fetch.

        POST-only and CSRF protected on purpose: this drives a real browser fetch and
        writes a temporary watch dir, so as a GET it could be triggered cross-origin
        (or by any tag/link that issues a GET) without the operator's consent.
        """
        import base64
        from requests.structures import CaseInsensitiveDict
        from changedetectionio import content_fetchers

        # Opportunistically sweep snapshots that were fetched but never saved.
        datastore.cleanup_temporary_watches()

        # This endpoint makes the server-side browser fetch an arbitrary URL and returns the
        # rendered result (screenshot + xpath element data) straight back in the HTTP response, so
        # it is a direct SSRF-with-exfiltration primitive if left unvalidated. It used to only
        # check startswith('http://', 'https://'), which skipped the private-IP gate AND the
        # backslash/parser-differential rejection of GHSA-rph4-96w6-q594 (GHSA-56fq-63vj-9992).
        # Note this fetch never reaches difference_detection_processor.call_browser(), so it gets
        # no gating from there - it has to validate for itself.
        # Why there is no preview is answered as text and nothing else (GHSA-pggv-vxjf-c8rh): it can hold the URL
        # that was asked for, or what a browser answered
        url = (request.form.get('url') or '').strip()
        if not url.lower().startswith('http'):
            url='https://' + url

        ok, reason = is_fetch_url_allowed(url)
        if not ok:
            logger.warning(f"Add-watch snapshot: refused '{url}' - {reason}")
            return plaintext_response(reason, 400)

        # Which browser to preview with. The page posts the one picked in its browser list;
        # with nothing asked for we fall back to whatever it would have preselected.
        # Either way it has to be able to render a preview - the plain HTTP client
        # produces no screenshot and no element data, so previewing with it is pointless
        # (and it used to be the silent default here, see the system-default bug). The
        # capability check resolves 'system' and saved browser-config ids for itself, so a
        # made-up value can never get as far as launching a browser.
        selected = (request.form.get('fetch_backend') or '').strip() or browser_config.default_visual_browser(datastore)
        if not selected or not browser_config.is_visual_capable(selected, datastore):
            logger.warning(f"Add-watch snapshot: refused browser '{selected}' for '{url}'")
            return plaintext_response(gettext('No interactive browser available that can render a live preview '
                                               '(needs screenshots + element data)'), 400)

        # Resolve the selector to its concrete engine name + FetcherConfig (a saved browser config
        # maps to its base_fetcher and its profile; a built-in engine maps to itself), so the
        # preview runs with the viewport / locale / timezone the saved watch will use.
        engine_name = browser_config.resolve_backend(selected, datastore)
        _entry, _engine, fetcher_config = datastore.browser_config_store.engine_and_config(selected)
        logger.debug(f"Add-watch snapshot: fetching '{url}' using selected browser '{selected}' "
                     f"(engine '{engine_name}', viewport {fetcher_config.viewport_width}x"
                     f"{fetcher_config.viewport_height})")

        fetcher_class = getattr(content_fetchers, engine_name, None)
        if fetcher_class is None:
            return plaintext_response(f"Unknown browser engine '{engine_name}'", 400)

        # A browser that was added in Settings: the same limit on its address as a check has
        if fetcher_config.connection_url:
            from changedetectionio.processors.base import difference_detection_processor
            refused, _proxy_url, checked_browser_url = difference_detection_processor.settings_endpoints_checked(
                datastore, None, fetcher_config.connection_url)
            if refused:
                logger.warning(f"Add-watch snapshot: refused browser '{selected}' - {refused}")
                return plaintext_response(refused, 400)
            fetcher_config = fetcher_config.model_copy(update={'connection_url': checked_browser_url})

        # Instantiate + drive the fetcher the same way difference_detection_processor.call_browser
        # does, minus the persisted-watch plumbing. The fetcher's run() manages its own browser
        # lifecycle and populates .screenshot / .xpath_data / .content.
        fetcher = fetcher_class(proxy_override=None, custom_browser_connection_url=None, screenshot_format='JPEG')
        fetcher.backend_name = engine_name
        fetcher.browser_config = fetcher_config

        request_headers = CaseInsensitiveDict()
        if fetcher.browser_config:
            fetcher.browser_config.apply_user_agent(request_headers)
        request_headers.update(datastore.get_all_base_headers())

        try:
            _run_coro_blocking(fetcher.run(
                url=url,
                request_headers=request_headers,
                request_method='GET',
                request_body=None,
                fetch_favicon=False,          # not needed for the preview
                empty_pages_are_a_change=True, # be lenient - previewing, not change-detecting
                ignore_status_codes=True,      # show whatever the page returns
                # Timeout comes from the browser profile (default 45s), not any plain html_requests
                # setting - this flow only ever drives screenshot-capable browsers.
                timeout=fetcher_config.timeout,
            ))
        except Exception as e:
            logger.error(f"Add-watch snapshot fetch failed for {url}: {e}")
            if 'ECONNREFUSED' in str(e):
                return plaintext_response(gettext('Unable to start the Playwright Browser session, is sockpuppetbrowser running? '
                                                   'The live preview needs a fetcher that supports Javascript and screenshots.'), 502)
            return plaintext_response(str(e).splitlines()[0] if str(e) else gettext('Could not fetch the page'), 502)

        screenshot = fetcher.screenshot
        xpath_data = fetcher.xpath_data
        html = fetcher.content

        if not screenshot:
            return plaintext_response(gettext('Could not capture a screenshot for that URL'), 502)

        # Park the freshly-fetched data in final watch on-disk format so that, if the user
        # clicks Watch / Edit & Watch, we can promote it into a real watch with a single
        # rename() instead of fetching the page all over again.
        import json, zlib, uuid as uuid_builder  # os is imported at module level
        temp_uuid = str(uuid_builder.uuid4())
        temp_dir = datastore.get_temporary_watch_dir(temp_uuid)
        try:
            os.makedirs(temp_dir, exist_ok=True)
            with open(os.path.join(temp_dir, "last-screenshot.png"), 'wb') as f:
                f.write(screenshot)
            with open(os.path.join(temp_dir, "elements.deflate"), 'wb') as f:
                f.write(zlib.compress(json.dumps(xpath_data).encode()))
            # The fetch result the processor will run against on submit (one-shot, consumed
            # by difference_detection_processor.call_browser). Only written when we got HTML.
            if html:
                with open(os.path.join(temp_dir, "preload-fetch.json"), 'w', encoding='utf-8') as f:
                    json.dump({"content": html, "status_code": 200,
                               "headers": {"content-type": "text/html"}}, f)
            # This directory becomes the new watch's data_dir on submit, so the watch's own
            # settings file is where the previewing browser belongs: record it here and the
            # saved watch checks with the browser that actually rendered this snapshot,
            # instead of falling back to a system default that may not even do screenshots.
            # Read back by make_temporary_watch_active_watch(); commit() then rewrites it in full.
            with open(os.path.join(temp_dir, "watch.json"), 'w', encoding='utf-8') as f:
                json.dump({"fetch_backend": selected}, f)
        except Exception as e:
            logger.error(f"Add-watch snapshot: could not park temporary data for {url}: {e}")
            temp_uuid = None

        # Optional per-processor previews of what each would read off this page (e.g. restock shows
        # the detected price/stock). Computed once here from the fetched HTML for every processor
        # offered on the page; the client shows the one for the selected processor and swaps on
        # change. Only processors that implement the hook and return something are included.
        previews = {}
        if html:
            from changedetectionio import processors
            for pname, _ in processors.available_processors(processor_filter={'supports_visual_selector': True}):
                preview = processors.get_processor_preview(datastore, pname, html, url=url)
                if preview:
                    previews[pname] = preview

        return jsonify({
            "temporary_uuid": temp_uuid,
            "screenshot": f"data:image/jpeg;base64,{base64.b64encode(screenshot).decode('ascii')}",
            "xpath_data": xpath_data,
            "processor_previews": previews,
        })

    return add_watch_ui_blueprint

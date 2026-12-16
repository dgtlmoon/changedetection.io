import os
from copy import deepcopy
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, available_timezones
import secrets
import time
import flask_login
from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_babel import gettext

from changedetectionio.store import ChangeDetectionStore
from changedetectionio.auth_decorator import login_optionally_required


def construct_blueprint(datastore: ChangeDetectionStore):
    from changedetectionio.llm.evaluator import is_llm_features_disabled
    settings_blueprint = Blueprint('settings', __name__, template_folder="templates")
    # The AI settings pages and their helpers, /settings/ai/llm and /settings/ai/mcp (blueprint/settings/llm),
    # not registered at all with LLM_FEATURES_DISABLED
    if not is_llm_features_disabled():
        from changedetectionio.blueprint.settings.llm import construct_llm_blueprint
        settings_blueprint.register_blueprint(construct_llm_blueprint(datastore), url_prefix='/ai')

        @settings_blueprint.route("/llm", methods=['GET'], strict_slashes=False)
        @login_optionally_required
        def old_llm_settings_url():
            # The AI / LLM page was at /settings/llm before (#4637), keep old bookmarks and links working
            return redirect(url_for('settings.llm.llm_settings_page'))

    # Notification settings live in their own child blueprint so future backends
    # (simple_email, webhooks, etc.) slot in as /settings/notifications/<backend>
    # without further URL-shaping churn.
    from changedetectionio.blueprint.settings.notifications import construct_notifications_blueprint
    settings_blueprint.register_blueprint(
        construct_notifications_blueprint(datastore), url_prefix='/notifications',
    )

    @settings_blueprint.route("/proxies", methods=['GET', 'POST'])
    @login_optionally_required
    def proxies_page():
        """The proxies added in the UI (settings.requests.extra_proxies) and the CAPTCHA / proxy
        provider notes - the Proxies tab next to Browsers (/settings/browsers)."""
        from changedetectionio.validate_url import settings_proxies_refused

        def private_proxy_warnings():
            """A proxy that is saved at a private address that is not allowed (it is from before that limit): checks
            that use it are refused, say so here by its name. Only these few, and only on this page."""
            refused_note = gettext("Until then, checks that use it are refused.")
            return [f"{reason} {refused_note}" for reason in settings_proxies_refused(datastore.data['settings']['requests'])]

        from changedetectionio import forms
        if request.method == 'POST':
            # Only what was submitted: with the stored list passed as well, a row posted without
            # one of its fields would quietly take that field from the stored row at its position
            form = forms.ProxiesSettingsForm(formdata=request.form)
        else:
            stored = datastore.data['settings']['requests'].get('extra_proxies') or []
            form = forms.ProxiesSettingsForm(data={'requests': {'extra_proxies': stored}})
        if request.method == 'POST':
            if form.validate():
                datastore.data['settings']['requests']['extra_proxies'] = form.data['requests']['extra_proxies']
                datastore.commit()
                flash(gettext("Settings updated."))
                for warning in private_proxy_warnings():
                    flash(warning, 'warning')
                return redirect(url_for('settings.proxies_page'))
            flash(gettext("An error occurred, please see below."), "error")
        return render_template("proxies.html",
                               extra_title=f" - {gettext('Proxies')}",
                               form=form,
                               private_endpoint_warnings=private_proxy_warnings())

    @settings_blueprint.route("", methods=['GET', "POST"])
    @login_optionally_required
    def settings_page():
        from changedetectionio import forms
        from changedetectionio.pluggy_interface import (
            get_plugin_settings_tabs,
            load_plugin_settings,
            save_plugin_settings
        )


        default = deepcopy(datastore.data['settings'])

        if datastore.proxy_list is not None:
            available_proxies = list(datastore.proxy_list.keys())
            # When enabled
            system_proxy = datastore.data['settings']['requests']['proxy']
            # In the case it doesnt exist anymore
            if not system_proxy in available_proxies:
                system_proxy = None

            default['requests']['proxy'] = system_proxy if system_proxy is not None else available_proxies[0]
            # Used by the form handler to keep or remove the proxy settings
            default['proxy_list'] = available_proxies[0]

        # Don't use form.data on POST so that it doesnt overrid the checkbox status from the POST status
        # Plugin sections (hook settings_form_section, scope 'global'), saved in
        # settings.application.plugin_settings
        from changedetectionio.plugin_settings import form_class_with_sections, get_settings_sections, save_sections
        plugin_sections = get_settings_sections('global')
        stored_plugin_settings = datastore.data['settings']['application'].get('plugin_settings') or {}
        for section in plugin_sections:
            default[section.field_name] = dict(stored_plugin_settings.get(section.plugin_id) or {})
        form = form_class_with_sections(forms.globalSettingsForm, plugin_sections)(
                                        formdata=request.form if request.method == 'POST' else None,
                                        data=default,
                                        extra_notification_tokens=datastore.get_unique_notification_tokens_available()
                                        )

        # The global "Default browser" was migrated to the /settings/browsers tab (its per-row radio
        # writes settings.application.fetch_backend). Drop the inherited fetch_backend field so a
        # settings save never renders, validates, or clobbers the default - /settings/browsers owns it now.
        del form.application.form.fetch_backend

        if datastore.proxy_list is None:
            # @todo - Couldn't get setattr() etc dynamic addition working, so remove it instead
            del form.requests.form.proxy
        else:
            form.requests.form.proxy.choices = []
            for p in datastore.proxy_list:
                form.requests.form.proxy.choices.append(tuple((p, datastore.proxy_list[p]['label'])))

        from changedetectionio.skins import available_skins
        skin_field = form.application.form.ui.form.skin
        skin_field.choices = list(skin_field.choices) + available_skins()

        if request.method == 'POST':
            # Password unset is a GET, but we can lock the session to a salted env password to always need the password
            if form.application.form.data.get('removepassword_button', False):
                # SALTED_PASS means the password is "locked" to what we set in the Env var
                if not os.getenv("SALTED_PASS", False):
                    datastore.remove_password()
                    flash(gettext("Password protection removed."), 'notice')
                    flask_login.logout_user()
                    return redirect(url_for('settings.settings_page'))

            if form.validate():
                # Don't set password to False when a password is set - should be only removed with the `removepassword` button
                app_update = dict(deepcopy(form.data['application']))

                # Never update password with '' or False (Added by wtforms when not in submission)
                if 'password' in app_update and not app_update['password']:
                    del (app_update['password'])

                # Notification fields live on the dedicated /settings/notifications page and are
                # no longer part of this form (#4554). Defensive - never let a save here clobber
                # the stored notification config should one get re-added to the application sub-form.
                for nf in ('notification_urls', 'notification_title', 'notification_body',
                           'notification_format', 'base_url'):
                    app_update.pop(nf, None)

                datastore.data['settings']['application'].update(app_update)
                problem = save_sections(form, plugin_sections, datastore.data['settings']['application'])
                if problem:
                    flash(problem, 'error')
                # The skin chosen here is the one shown from now on: a skin this browser was looking at through
                # ?skin= (kept in its session, see selected_skin_id) would otherwise go on hiding the choice
                from flask import session
                session.pop('skin', None)

                # Handle dynamic worker count adjustment
                old_worker_count = datastore.data['settings']['requests'].get('workers', 1)
                new_worker_count = form.data['requests'].get('workers', 1)

                datastore.data['settings']['requests'].update(form.data['requests'])
                datastore.commit()

                # Clear all checksums to force reprocessing with new settings
                # Global settings can affect watch behavior (filters, rendering, etc.)
                datastore.clear_all_last_checksums()

                # Adjust worker count if it changed
                if new_worker_count != old_worker_count:
                    from changedetectionio import worker_pool
                    from changedetectionio.flask_app import update_q, notification_q, app, datastore as ds

                    # Check CPU core availability and warn if worker count is high
                    cpu_count = os.cpu_count()
                    if cpu_count and new_worker_count >= (cpu_count * 0.9):
                        flash(gettext("Warning: Worker count ({worker_count}) is close to or exceeds available CPU cores ({cpu_count})").format(
                            worker_count=new_worker_count, cpu_count=cpu_count), 'warning')

                    result = worker_pool.adjust_async_worker_count(
                        new_count=new_worker_count,
                        update_q=update_q,
                        notification_q=notification_q,
                        app=app,
                        datastore=ds
                    )

                    if result['status'] == 'success':
                        flash(gettext("Worker count adjusted: {}").format(result['message']), 'notice')
                    elif result['status'] == 'not_supported':
                        flash(gettext("Dynamic worker adjustment not supported for sync workers"), 'warning')
                    elif result['status'] == 'error':
                        flash(gettext("Error adjusting workers: {}").format(result['message']), 'error')

                if not os.getenv("SALTED_PASS", False) and len(form.application.form.password.encrypted_password):
                    datastore.data['settings']['application']['password'] = form.application.form.password.encrypted_password
                    datastore.commit()
                    flash(gettext("Password protection enabled."), 'notice')
                    flask_login.logout_user()
                    # Realtime connections opened before this password must log in too
                    from flask import current_app
                    from changedetectionio.realtime.socket_server import disconnect_all_clients
                    disconnect_all_clients(current_app)
                    return redirect(url_for('watchlist.index'))

                # Also save plugin settings from the same form submission
                plugin_tabs_list = get_plugin_settings_tabs()
                for tab in plugin_tabs_list:
                    plugin_id = tab['plugin_id']
                    form_class = tab['form_class']

                    # Instantiate plugin form with POST data
                    plugin_form = form_class(formdata=request.form)

                    # Save plugin settings (validation is optional for plugins)
                    if plugin_form.data:
                        save_plugin_settings(datastore.datastore_path, plugin_id, plugin_form.data)

                flash(gettext("Settings updated."))

            else:
                flash(gettext("An error occurred, please see below."), "error")

        # Convert to ISO 8601 format, all date/time relative events stored as UTC time
        utc_time = datetime.now(ZoneInfo("UTC")).isoformat()

        # Get active plugins
        from changedetectionio.pluggy_interface import get_active_plugins
        import sys
        active_plugins = get_active_plugins()
        python_version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"

        # Calculate uptime in seconds
        uptime_seconds = time.time() - datastore.start_time

        # Get plugin settings tabs and instantiate forms
        plugin_tabs = get_plugin_settings_tabs()
        plugin_forms = {}

        for tab in plugin_tabs:
            plugin_id = tab['plugin_id']
            form_class = tab['form_class']

            # Load existing settings
            settings = load_plugin_settings(datastore.datastore_path, plugin_id)

            # Instantiate the form with existing settings
            plugin_forms[plugin_id] = form_class(data=settings)

        # Read-only label for the global "Default browser" (managed on the /settings/browsers tab).
        from changedetectionio.model.browser_config import list_builtin_browsers
        _default_id = datastore.get_default_backend()
        _default_entry = datastore.browser_config_store.get(_default_id)
        if _default_entry:
            default_browser_label = _default_entry.get('label') or _default_id
        else:
            default_browser_label = dict((b['id'], b['label']) for b in list_builtin_browsers()).get(_default_id, _default_id)

        # "Log out all sessions": the browsers that are logged in, when there is a password to log in with
        login_sessions_list = []
        if datastore.data['settings']['application'].get('password') or os.getenv("SALTED_PASS", False):
            from flask import session
            from changedetectionio import login_sessions
            from changedetectionio.flask_app import password_fingerprint
            login_sessions_list = login_sessions.listed(datastore.datastore_path, password_fingerprint(),
                                                        current_id=session.get(login_sessions.SESSION_KEY))

        output = render_template("settings.html",
                                extra_title=f" - {gettext('Settings')}",
                                section_title=gettext('Settings'),
                                plugin_settings_sections=plugin_sections,
                                active_plugins=active_plugins,
                                default_browser_label=default_browser_label,
                                api_key=datastore.data['settings']['application'].get('api_access_token'),
                                python_version=python_version,
                                uptime_seconds=uptime_seconds,
                                # None unless PAGE_WATCH_LIMIT is set, which hides the row entirely
                                watch_limit=datastore.watch_limit,
                                available_timezones=sorted(available_timezones()),
                                emailprefix=os.getenv('NOTIFICATION_MAIL_BUTTON_PREFIX', False),
                                extra_notification_token_placeholder_info=datastore.get_unique_notification_token_placeholders_available(),
                                form=form,
                                login_sessions=login_sessions_list,
                                hide_remove_pass=os.getenv("SALTED_PASS", False),
                                min_system_recheck_seconds=int(os.getenv('MINIMUM_SECONDS_RECHECK_TIME', 3)),
                                settings_application=datastore.data['settings']['application'],
                                timezone_default_config=datastore.data['settings']['application'].get('scheduler_timezone_default'),
                                utc_time=utc_time,
                                plugin_tabs=plugin_tabs,
                                plugin_forms=plugin_forms,
                                )

        return output

    @settings_blueprint.route("/reset-api-key", methods=['POST'])
    @login_optionally_required
    def settings_reset_api_key():
        secret = secrets.token_hex(16)
        datastore.data['settings']['application']['api_access_token'] = secret
        datastore.commit()
        flash(gettext("API Key was regenerated."))
        return redirect(url_for('settings.settings_page')+'#api')
        
    @settings_blueprint.route("/log-out-all-sessions", methods=['POST'])
    @login_optionally_required
    def log_out_all_sessions():
        """Every browser that is logged in has to log in again, this one too. The password stays."""
        if datastore.data['settings']['application'].get('password') or os.getenv("SALTED_PASS", False):
            from flask import session
            from changedetectionio import login_sessions
            from changedetectionio.flask_app import log_out_all_sessions as end_all_logins
            end_all_logins()
            session.pop(login_sessions.SESSION_KEY, None)
            flask_login.logout_user()
            flash(gettext("All sessions were logged out."), 'notice')
        return redirect(url_for('settings.settings_page'))

    # The address the notification debug log had: what it showed is on the notification activity page
    @settings_blueprint.route("/notification-logs", methods=['GET'])
    @login_optionally_required
    def notification_logs():
        return redirect(url_for('settings.notifications.queue'))

    @settings_blueprint.route("/toggle-all-paused", methods=['POST'])
    @login_optionally_required
    def toggle_all_paused():
        current_state = datastore.data['settings']['application'].get('all_paused', False)
        datastore.data['settings']['application']['all_paused'] = not current_state
        datastore.commit()

        if datastore.data['settings']['application']['all_paused']:
            flash(gettext("Automatic scheduling paused - checks will not be queued."), 'notice')
        else:
            flash(gettext("Automatic scheduling resumed - checks will be queued normally."), 'notice')

        return redirect(url_for('watchlist.index'))

    @settings_blueprint.route("/toggle-all-muted", methods=['POST'])
    @login_optionally_required
    def toggle_all_muted():
        current_state = datastore.data['settings']['application'].get('all_muted', False)
        datastore.data['settings']['application']['all_muted'] = not current_state
        datastore.commit()

        if datastore.data['settings']['application']['all_muted']:
            flash(gettext("All notifications muted."), 'notice')
        else:
            flash(gettext("All notifications unmuted."), 'notice')

        return redirect(url_for('watchlist.index'))

    return settings_blueprint
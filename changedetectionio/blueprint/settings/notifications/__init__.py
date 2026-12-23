"""
Notification settings — child blueprint of /settings.

Registered by the parent settings blueprint at url_prefix='/notifications', so the
URLs land at /settings/notifications/<backend>. Today the only backend is apprise;
future backends (simple_email, raw webhooks, etc.) slot in as sibling routes here
without re-shaping the URL space again.

The eventual data-model refactor is to give each notification config its own
uuid (`notification_uuid`) referenced from global/watch/group settings, instead
of inlining apprise URL strings on every record — that's not done here; this
file just gives that future work a stable home.
"""
import os

from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from flask_babel import gettext

from changedetectionio.store import ChangeDetectionStore
from changedetectionio.auth_decorator import login_optionally_required


def construct_notifications_blueprint(datastore: ChangeDetectionStore):
    notifications_blueprint = Blueprint(
        'notifications', __name__,
        template_folder="templates",
    )

    @notifications_blueprint.route("/", methods=['GET'])
    @login_optionally_required
    def index():
        # /settings/notifications/ → apprise (only backend for now).
        # When a second backend lands this becomes a chooser.
        return redirect(url_for('settings.notifications.apprise'))

    # JSON for the notification setup widget (static/js/notification-setup.js), also used on the
    # watch and group edit pages. See notification/apprise_form.py.
    # ---- Notification activity: everything that is waiting, failed or was delivered, in one list -------------
    # A plain GET page: the list is one query of the notification queue handler (notification_delivery/), the
    # filters, the page and the selected notification are all in the address.

    PER_PAGE_CHOICES = (25, 50, 100, 200)
    PER_PAGE_DEFAULT = 50
    PER_PAGE_COOKIE = 'notifications_per_page'

    def _queue_handler():
        from changedetectionio import notification_delivery
        return notification_delivery.get_handler()

    # The status the other end answered with, where an attempt's error text has one
    # ("... error=400.", "returned 400 Bad Request", "status code: 503", "HTTP 404")
    import re
    _HTTP_STATUS = re.compile(r'(?:error=|status(?:[ _]code)?[=: ]+|returned |responded with |HTTP(?:/[\d.]+)?[ :]+)([1-5]\d\d)\b', re.I)

    # ... or that starts with one ("400 Bad Request: ...")
    _HTTP_STATUS_FIRST = re.compile(r'^\s*([1-5]\d\d)\s+[A-Za-z]')

    _LOG_PREFIX = re.compile(r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:,\d+)? - [A-Z]+ - ')

    def _attempt_headline(error):
        """One line of an attempt's error to show for it: what went wrong and not the sender's whole log - the
        last warning or error of it, else its first line."""
        lines = [line.strip() for line in (error or '').splitlines() if line.strip()]
        if not lines:
            return ''
        serious = [line for line in lines if ' - WARNING - ' in line or ' - ERROR - ' in line or ' - CRITICAL - ' in line]
        return _LOG_PREFIX.sub('', (serious[-1] if serious else lines[0]))[:300]

    def _describe_attempts(attempts):
        import datetime
        for number, attempt in enumerate(attempts or [], start=1):
            attempt['number'] = number
            attempt['status_code'] = _attempt_status(attempt.get('error'))
            attempt['headline'] = _attempt_headline(attempt.get('error'))
            # A send that worked keeps the sender's debug log in 'log', one that failed has it as its 'error'
            error = attempt.get('error') or ''
            attempt['full_log'] = attempt.get('log') or (error if len(error.strip().splitlines()) > 1 else '')
            attempt['time_label'] = datetime.datetime.fromtimestamp(attempt.get('at') or 0).strftime('%H:%M:%S')
        return attempts or []

    def _attempt_status(error):
        found = _HTTP_STATUS_FIRST.match(error or '') or _HTTP_STATUS.search(error or '')
        return found.group(1) if found else None

    def _rendered(handler, item_id):
        """{'title', 'body'} of a notification as it is sent, or {'error'} when it cannot even be made (a template
        that does not parse ...). Made the way a send makes it, to the null:// service, so nothing goes anywhere."""
        n_object = handler.peek(item_id)
        if n_object is None:
            return None
        if n_object.get('tokens_rendered'):
            # Finished when it was queued: what it holds is what is sent
            from changedetectionio.notification.handler import diff_markers_as_words
            body = n_object.get('notification_body') or ''
            shown = diff_markers_as_words(body)
            # (The one service that is given the diff's markers and colours them itself)
            return {'title': n_object.get('notification_title') or '', 'body': shown, 'coloured_by_service': shown != body}
        try:
            from changedetectionio.notification.handler import process_notification
            n_object['notification_urls'] = ['null://']
            n_object['screenshot'] = None
            sent = process_notification(n_object, datastore)
            if not sent:
                return None
            return {'title': str(sent[0].get('title') or ''), 'body': str(sent[0].get('body') or '')}
        except Exception as e:
            return {'error': str(e)}

    def _per_page():
        try:
            per_page = int(request.args.get('per_page') or request.cookies.get(PER_PAGE_COOKIE) or PER_PAGE_DEFAULT)
        except ValueError:
            per_page = PER_PAGE_DEFAULT
        return per_page if per_page in PER_PAGE_CHOICES else PER_PAGE_DEFAULT

    def _queue_filters():
        """The filters of the address, as arguments for url_for() to come back to the same list"""
        from changedetectionio.notification_delivery import STATES
        states = [state for state in request.args.getlist('state') if state in STATES]
        # (?uuid= is the same as ?watch=)
        return {'state': states or None, 'type': request.args.get('type') or None,
                'watch': request.args.get('watch') or request.args.get('uuid') or None}

    @notifications_blueprint.route("/queue", methods=['GET'])
    @login_optionally_required
    def queue():
        import datetime
        from flask import make_response
        from changedetectionio.notification_delivery import STATES, NotificationQuery

        handler = _queue_handler()
        filters = _queue_filters()
        per_page = _per_page()
        try:
            page_number = max(1, int(request.args.get('page', 1)))
        except ValueError:
            page_number = 1

        page = None
        if handler:
            # Opening the list is having seen what failed: the red count on the menu starts again from nothing
            handler.acknowledge_failed()
            page = handler.query(NotificationQuery(states=tuple(filters['state'] or ()), type=filters['type'],
                                                   watch_uuid=filters['watch'], offset=(page_number - 1) * per_page,
                                                   limit=per_page, with_attempts=True))
        items = page.items if page else []
        total = page.total if page else 0

        # Grouped by day, with the watch's name from what is in memory already
        watches = datastore.data['watching']
        today = datetime.date.today()
        days = []
        for item in items:
            watch = watches.get(item.get('watch_uuid'))
            item['watch_label'] = watch.label if watch else None
            # Every try that was made is a line of its own under it
            item['attempts_log'] = _describe_attempts(item.get('attempts_log'))
            when = datetime.datetime.fromtimestamp(item['when'])
            item['time_label'] = when.strftime('%H:%M:%S')
            if when.date() == today:
                day = gettext('Today')
            elif when.date() == today - datetime.timedelta(days=1):
                day = gettext('Yesterday')
            else:
                day = when.strftime('%d %b %Y')
            if not days or days[-1]['label'] != day:
                days.append({'label': day, 'items': []})
            days[-1]['items'].append(item)

        selected = handler.get_item(request.args.get('id')) if handler and request.args.get('id') else None
        paused = bool(handler and handler.is_paused())
        # A failed one can be changed and sent again, a waiting one while nothing is being sent (the menu's "Edit")
        can_edit_selected = bool(selected and handler.can_edit(selected))
        editing = bool(can_edit_selected and request.args.get('edit'))
        # What actually goes out for the selected one: its title and body with every token filled in
        rendered = _rendered(handler, selected['id']) if selected else None
        if selected:
            from changedetectionio.notification import valid_notification_formats
            # "HTML Color" for 'htmlcolor'
            selected['style_label'] = valid_notification_formats.get(selected.get('style'), selected.get('style'))
            _describe_attempts(selected.get('attempts_log'))
            selected_watch = watches.get(selected.get('watch_uuid'))
            selected['watch_label'] = selected_watch.label if selected_watch else None

        filter_watch = watches.get(filters['watch']) if filters['watch'] else None
        # The "Failed" tab is this list with only what failed, and above it how a notification gets there
        failed_view = filters['state'] == ['failed']
        retry_policy = handler.retry_policy() if handler and failed_view else None
        if retry_policy:
            from changedetectionio.flask_app import _jinja2_filter_format_duration
            retry_policy['delays_label'] = ', '.join(_jinja2_filter_format_duration(seconds) for seconds in retry_policy['delays'])
        output = render_template('notification-queue.html',
                                 extra_title=f" - {gettext('Notifications')}",
                                 section_title=gettext('Notifications: Activity / Queue'),
                                 days=days,
                                 total=total,
                                 page_number=page_number,
                                 page_count=max(1, -(-total // per_page)),
                                 per_page=per_page,
                                 per_page_choices=PER_PAGE_CHOICES,
                                 filters=filters,
                                 filter_watch_label=filter_watch.label if filter_watch else filters['watch'],
                                 states=STATES,
                                 state_counts=page.state_counts if page else {},
                                 types=page.types if page else [],
                                 selected=selected,
                                 editing=editing,
                                 can_edit_selected=can_edit_selected,
                                 # For the list of tokens under the edit form, as on the settings page
                                 extra_notification_token_placeholder_info=datastore.get_unique_notification_token_placeholders_available() if editing else None,
                                 settings_application=datastore.data['settings']['application'],
                                 rendered=rendered,
                                 paused=paused,
                                 failed_view=failed_view,
                                 retry_policy=retry_policy,
                                 can_pause=bool(handler and handler.can_pause),
                                 updated_at=datetime.datetime.now().strftime('%H:%M:%S'),
                                 list_message=handler.list_message() if handler else None)
        response = make_response(output)
        if request.args.get('per_page'):
            response.set_cookie(PER_PAGE_COOKIE, str(per_page), max_age=60 * 60 * 24 * 365, samesite='Lax')
        return response

    # The addresses the three lists had, and a notification's own
    @notifications_blueprint.route("/queue/failed", methods=['GET'])
    @login_optionally_required
    def queue_failed():
        return redirect(url_for('settings.notifications.queue', state='failed'))

    @notifications_blueprint.route("/queue/sent", methods=['GET'])
    @login_optionally_required
    def queue_sent():
        return redirect(url_for('settings.notifications.queue', state='sent'))

    # Under its own item/ so that an ID can never be taken for "failed" or "sent"
    @notifications_blueprint.route("/queue/item/<string:item_id>", methods=['GET'])
    @login_optionally_required
    def queue_item(item_id):
        handler = _queue_handler()
        if not handler or not handler.get_item(item_id):
            flash(gettext("That notification is not there any more."), 'error')
            return redirect(url_for('settings.notifications.queue'))
        return redirect(url_for('settings.notifications.queue', id=item_id, _anchor=f'nq-item-{item_id}'))

    @notifications_blueprint.route("/queue/pause", methods=['POST'])
    @login_optionally_required
    def queue_pause():
        handler = _queue_handler()
        if handler and handler.can_pause:
            paused = request.form.get('paused') == 'on'
            handler.set_paused(paused)
            if paused:
                flash(gettext("Sending is paused. Notifications wait here, to be edited or sent one by one."), 'notice')
            else:
                flash(gettext("Sending is on again."))
        return redirect(url_for('settings.notifications.queue'))

    @notifications_blueprint.route("/queue/item/<string:item_id>/send-now", methods=['POST'])
    @login_optionally_required
    def queue_item_send_now(item_id):
        handler = _queue_handler()
        if handler and handler.send_now(item_id):
            flash(gettext("Sending that one now, the rest stay paused."))
        else:
            flash(gettext("That notification is not waiting any more."), 'error')
        return redirect(url_for('settings.notifications.queue'))

    @notifications_blueprint.route("/queue/item/<string:item_id>/edit", methods=['POST'])
    @login_optionally_required
    def queue_item_edit(item_id):
        handler = _queue_handler()
        if handler and handler.update_item(item_id, title=request.form.get('notification_title', ''),
                                           body=request.form.get('notification_body', '')):
            # "Save and send again" on a failed one
            if request.form.get('send') and handler.replay(item_id):
                flash(gettext("Notification changed and queued to be sent again."))
            else:
                flash(gettext("Notification changed."))
        else:
            flash(gettext("That notification cannot be changed: it is being sent, or was sent already."), 'error')
        return redirect(url_for('settings.notifications.queue', id=item_id, _anchor=f'nq-item-{item_id}'))

    @notifications_blueprint.route("/queue/item/<string:item_id>/replay", methods=['POST'])
    @login_optionally_required
    def queue_item_replay(item_id):
        handler = _queue_handler()
        if handler and handler.replay(item_id):
            flash(gettext("Queued to be sent again."))
        else:
            flash(gettext("That notification is not there any more."), 'error')
        return redirect(url_for('settings.notifications.queue'))

    @notifications_blueprint.route("/queue/item/<string:item_id>/delete", methods=['POST'])
    @login_optionally_required
    def queue_item_delete(item_id):
        handler = _queue_handler()
        if handler and handler.delete(item_id):
            flash(gettext("Deleted."))
        else:
            flash(gettext("That notification is not there any more."), 'error')
        return redirect(url_for('settings.notifications.queue'))

    @notifications_blueprint.route("/apprise/services", methods=['GET'])
    @login_optionally_required
    def apprise_services():
        from changedetectionio.notification.apprise_form import list_services
        return jsonify(list_services(request.args.get('q')))

    @notifications_blueprint.route("/apprise/service/<string:schema>", methods=['GET'])
    @login_optionally_required
    def apprise_service(schema):
        from flask_babel import get_locale
        from changedetectionio.notification.apprise_form import describe_service
        form = describe_service(schema, lang=get_locale())
        if not form:
            return jsonify({'error': gettext('Unknown notification service')}), 404
        return jsonify(form)

    @notifications_blueprint.route("/apprise/build", methods=['POST'])
    @login_optionally_required
    def apprise_build():
        from changedetectionio.notification.apprise_form import build_url
        data = request.get_json(silent=True) or {}
        result = build_url(data.get('schema'), values=data.get('values') or {},
                           secure=data.get('secure', True), extra=data.get('extra') or {})
        return jsonify(result), (400 if 'error' in result else 200)

    @notifications_blueprint.route("/apprise", methods=['GET', 'POST'])
    @login_optionally_required
    def apprise():
        from changedetectionio import forms

        app_settings = datastore.data['settings']['application']
        # Seed the form with the currently stored values so GET (and a failed
        # POST that re-renders) shows what's persisted, not WTForms defaults.
        default = {
            'notification_urls': app_settings.get('notification_urls') or [],
            'notification_title': app_settings.get('notification_title') or '',
            'notification_body': app_settings.get('notification_body') or '',
            'notification_format': app_settings.get('notification_format') or '',
            'base_url': app_settings.get('base_url') or '',
            'notification_errors_urls': app_settings.get('notification_errors_urls') or [],
        }

        form = forms.globalSettingsAppriseNotificationForm(
            formdata=request.form if request.method == 'POST' else None,
            data=default,
            extra_notification_tokens=datastore.get_unique_notification_tokens_available(),
        )

        if request.method == 'POST' and form.validate():
            for field in ('notification_urls', 'notification_title', 'notification_body',
                          'notification_format', 'base_url', 'notification_errors_urls'):
                app_settings[field] = form.data.get(field)
            datastore.commit()
            flash(gettext("Settings updated."))
            return redirect(url_for('settings.notifications.apprise'))
        elif request.method == 'POST':
            flash(gettext("An error occurred, please see below."), "error")

        return render_template(
            "apprise.html",
            extra_title=f" - {gettext('Settings')} - {gettext('Notifications')}",
            section_title=gettext('Notifications'),
            form=form,
            emailprefix=os.getenv('NOTIFICATION_MAIL_BUTTON_PREFIX', False),
            extra_notification_token_placeholder_info=datastore.get_unique_notification_token_placeholders_available(),
            settings_application=app_settings,
        )

    return notifications_blueprint

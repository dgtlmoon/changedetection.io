import os
import re
from loguru import logger
from wtforms.widgets.core import TimeInput
from flask_babel import gettext, lazy_gettext as _l, lazy_pgettext

from changedetectionio.blueprint.menu_modes import MENU_SIDEBAR_ACTIONMODES, MENU_SIDEBAR_ACTIONMODES_DEFAULT
from changedetectionio.blueprint.rss import RSS_FORMAT_TYPES, RSS_TEMPLATE_TYPE_OPTIONS, RSS_TEMPLATE_HTML_DEFAULT
from changedetectionio.llm.ui_strings import LLM_INTENT_WATCH_PLACEHOLDER
from changedetectionio.llm.evaluator import (
    DEFAULT_CHANGE_SUMMARY_PROMPT,
    LLM_DEFAULT_MAX_SUMMARY_TOKENS,
    LLM_DEFAULT_THINKING_BUDGET,
    LLM_PROMPT_MODE_APPEND,
    LLM_PROMPT_MODE_REPLACE,
)
from changedetectionio.conditions.form import ConditionFormRow
from changedetectionio.notification_service import NotificationContextData
from changedetectionio.strtobool import strtobool
from changedetectionio import processors

from wtforms import (
    BooleanField,
    Form,
    Field,
    FloatField,
    HiddenField,
    IntegerField,
    PasswordField,
    RadioField,
    SelectField,
    SelectMultipleField,
    StringField,
    SubmitField,
    TextAreaField,
    validators,
    widgets
)
from flask_wtf.file import FileField, FileAllowed
from wtforms.fields import FieldList
from wtforms.utils import unset_value

from wtforms.validators import ValidationError

from changedetectionio.widgets import TernaryNoneBooleanField

# default
# each select <option data-enabled="enabled-0-0"
from changedetectionio.browser_steps.browser_steps import browser_step_ui_config

from changedetectionio import html_tools, content_fetchers

from changedetectionio.notification import (
    USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH,
    valid_notification_formats,
)

from wtforms.fields import FormField

dictfilt = lambda x, y: dict([ (i,x[i]) for i in x if i in set(y) ])

valid_method = {
    'GET',
    'POST',
    'PUT',
    'PATCH',
    'DELETE',
    'OPTIONS',
}

default_method = 'GET'
allow_simplehost = not strtobool(os.getenv('BLOCK_SIMPLEHOSTS', 'False'))
REQUIRE_ATLEAST_ONE_TIME_PART_MESSAGE_DEFAULT=_l('At least one time interval (weeks, days, hours, minutes, or seconds) must be specified.')
REQUIRE_ATLEAST_ONE_TIME_PART_WHEN_NOT_GLOBAL_DEFAULT=_l('At least one time interval (weeks, days, hours, minutes, or seconds) must be specified when not using global settings.')

class StringListField(StringField):
    widget = widgets.TextArea()

    def _value(self):
        if self.data:
            # ignore empty lines in the storage
            data = list(filter(lambda x: len(x.strip()), self.data))
            # Apply strip to each line
            data = list(map(lambda x: x.strip(), data))
            return "\r\n".join(data)
        else:
            return u''

    # incoming
    def process_formdata(self, valuelist):
        if valuelist and len(valuelist[0].strip()):
            # Remove empty strings, stripping and splitting \r\n, only \n etc.
            self.data = valuelist[0].splitlines()
            # Remove empty lines from the final data
            self.data = list(filter(lambda x: len(x.strip()), self.data))
        else:
            self.data = []


class SaltyPasswordField(StringField):
    widget = widgets.PasswordInput()
    encrypted_password = ""

    def build_password(self, password):
        import base64
        import hashlib
        import secrets

        # Make a new salt on every new password and store it with the password
        salt = secrets.token_bytes(32)

        key = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, 100000)
        store = base64.b64encode(salt + key).decode('ascii')

        return store

    # incoming
    def process_formdata(self, valuelist):
        if valuelist:
            # Be really sure it's non-zero in length
            if len(valuelist[0].strip()) > 0:
                self.encrypted_password = self.build_password(valuelist[0])
                self.data = ""
        else:
            self.data = False

class StringTagUUID(StringField):

   # process_formdata(self, valuelist) handled manually in POST handler

    # Is what is shown when field <input> is rendered
    def _value(self):
        # Tag UUID to name, on submit it will convert it back (in the submit handler of init.py)
        if self.data and type(self.data) is list:
            tag_titles = []
            for i in self.data:
                tag = self.datastore.data['settings']['application']['tags'].get(i)
                if tag:
                    tag_title = tag.get('title')
                    if tag_title:
                        tag_titles.append(tag_title)

            return ', '.join(tag_titles)

        if not self.data:
            return ''

        # The names as they were sent, when the form is shown again because another field has an error.
        # (This said 'error' here: the field came back holding that word in place of the groups, and saving the
        # corrected form then put the watch in one group called "error".)
        if isinstance(self.data, str):
            return ', '.join(name.strip() for name in self.data.split(',') if name.strip())

        return ''

class TagChipsWidget(widgets.TextInput):
    """The text input of comma separated group names, followed by a <datalist> of every group there is
    (templates/_tag_chips_field.html). static/js/tag-chips.js, which the template brings along, makes one "chip"
    per group of it and offers the groups of the datalist while typing. Without the script it is the text input,
    with the browser's own suggestions from the datalist."""

    def __call__(self, field, **kwargs):
        from flask import render_template
        from flask_babel import gettext
        from markupsafe import Markup

        list_id = f"{field.id}-groups"
        css_class = kwargs.pop('class_', None) or kwargs.pop('class', None) or ''
        kwargs['class'] = f"{css_class} tag-chips".strip()
        kwargs['list'] = list_id
        # The browser must not put back what was in the box before (the Back button, a reload): the names are in
        # the value this is rendered with
        kwargs.setdefault('autocomplete', 'off')
        kwargs.setdefault('data-remove-label', gettext('Remove'))
        return Markup(render_template('_tag_chips_field.html',
                                      text_input=super().__call__(field, **kwargs),
                                      list_id=list_id,
                                      groups=field.all_groups()))


class StringTagUUIDAutocompleteChip(StringTagUUID):
    """The groups of a watch as chips, with the existing groups to pick from, see TagChipsWidget"""
    widget = TagChipsWidget()

    def all_groups(self):
        """Every group by name, with the colours of its label in the watch list"""
        from flask import current_app
        from changedetectionio.blueprint.tags.colour import tag_display_colours

        tags = current_app.config['DATASTORE'].data['settings']['application']['tags']
        groups = [{'title': (tag.get('title') or '').strip(), 'colours': tag_display_colours(tag)} for tag in tags.values()]
        return sorted((group for group in groups if group['title']), key=lambda group: group['title'].lower())


class WatchListGroupForm(Form):
    """The "Group" action of the watch list: the groups (as chips) to add the selected watches to"""
    bulk_groups = StringTagUUIDAutocompleteChip(_l('Group tag'), [validators.Optional()], default='')
    # Off unless ticked: the groups named are added to the ones a watch is in. Ticked, they take their place.
    bulk_groups_replace = BooleanField(_l('Also remove any existing group assigned'), default=False)


class FetcherRadioWidget:
    """The 'Fetch Method' radio list (<ul><li><input> <label>) with the fetcher's status icon at the start of each
    label, the same icon the watch list shows for it (the fetcher_option_icon macro of _helpers.html). An option
    without one ('System settings default', 'Not set') is the text alone."""

    def __call__(self, field, **kwargs):
        from flask import get_template_attribute
        from markupsafe import Markup, escape
        from wtforms.widgets import html_params

        icon_for = get_template_attribute('_helpers.html', 'fetcher_option_icon')
        kwargs.setdefault("id", field.id)
        html = [f"<ul {html_params(**kwargs)}>"]
        for subfield in field:
            html.append(
                f'<li>{subfield()} <label for="{escape(subfield.id)}">'
                f'{icon_for(subfield.data)}{escape(subfield.label.text)}</label></li>'
            )
        html.append("</ul>")
        return Markup("".join(html))


class LabelAfterInputTableWidget(widgets.TableWidget):
    """
    Variant of WTForms' TableWidget that renders the input cell before the label cell,
    so each row is <td>input</td><th>label</th> instead of the default <th>label</th><td>input</td>.
    """

    def __call__(self, field, **kwargs):
        from markupsafe import Markup
        from wtforms.widgets import html_params

        html = []
        if self.with_table_tag:
            kwargs.setdefault("id", field.id)
            html.append(f"<table {html_params(**kwargs)}>")
        hidden = ""
        for subfield in field:
            if subfield.type in ("HiddenField", "CSRFTokenField"):
                hidden += str(subfield)
            else:
                html.append(
                    f"<tr><td>{hidden}{subfield}</td><th>{subfield.label}</th></tr>"
                )
                hidden = ""
        if self.with_table_tag:
            html.append("</table>")
        if hidden:
            html.append(hidden)
        return Markup("".join(html))


class TimeDurationForm(Form):
    hours = SelectField(choices=[(f"{i}", f"{i}") for i in range(0, 25)], default="24",  validators=[validators.Optional()])
    minutes = SelectField(choices=[(f"{i}", f"{i}") for i in range(0, 60)], default="00", validators=[validators.Optional()])

class TimeStringField(Field):
    """
    A WTForms field for time inputs (HH:MM) that stores the value as a string.
    """
    widget = TimeInput()  # Use the built-in time input widget

    def _value(self):
        """
        Returns the value for rendering in the form.
        """
        return self.data if self.data is not None else ""

    def process_formdata(self, valuelist):
        """
        Processes the raw input from the form and stores it as a string.
        """
        if valuelist:
            time_str = valuelist[0]
            # Simple validation for HH:MM format
            if not time_str or len(time_str.split(":")) != 2:
                raise ValidationError(_l("Invalid time format. Use HH:MM."))
            self.data = time_str


class validateTimeZoneName(object):
    """
       Flask wtform validators wont work with basic auth
    """

    def __init__(self, message=None):
        self.message = message

    def __call__(self, form, field):
        from zoneinfo import available_timezones
        python_timezones = available_timezones()
        if field.data and field.data not in python_timezones:
            raise ValidationError(_l("Not a valid timezone name"))

class ScheduleLimitDaySubForm(Form):
    enabled = BooleanField(_l("not set"), default=True)
    start_time = TimeStringField(_l("Start At"), default="00:00", validators=[validators.Optional()])
    duration = FormField(TimeDurationForm, label=_l("Run duration"), widget=LabelAfterInputTableWidget())

class ScheduleLimitForm(Form):
    enabled = BooleanField(_l("Use time scheduler"), default=False)
    # Because the label for=""" doesnt line up/work with the actual checkbox
    monday = FormField(ScheduleLimitDaySubForm, label="")
    tuesday = FormField(ScheduleLimitDaySubForm, label="")
    wednesday = FormField(ScheduleLimitDaySubForm, label="")
    thursday = FormField(ScheduleLimitDaySubForm, label="")
    friday = FormField(ScheduleLimitDaySubForm, label="")
    saturday = FormField(ScheduleLimitDaySubForm, label="")
    sunday = FormField(ScheduleLimitDaySubForm, label="")

    timezone = StringField(_l("Optional timezone to run in"),
                                  render_kw={"list": "timezones"},
                                  validators=[validateTimeZoneName()]
                                  )
    def __init__(
        self,
        formdata=None,
        obj=None,
        prefix="",
        data=None,
        meta=None,
        **kwargs,
    ):
        super().__init__(formdata, obj, prefix, data, meta, **kwargs)
        self.monday.form.enabled.label.text=_l("Monday")
        self.tuesday.form.enabled.label.text = _l("Tuesday")
        self.wednesday.form.enabled.label.text = _l("Wednesday")
        self.thursday.form.enabled.label.text = _l("Thursday")
        self.friday.form.enabled.label.text = _l("Friday")
        self.saturday.form.enabled.label.text = _l("Saturday")
        self.sunday.form.enabled.label.text = _l("Sunday")


def validate_time_between_check_has_values(form):
    """
    Custom validation function for TimeBetweenCheckForm.
    Returns True if at least one time interval field has a value > 0.
    """
    res = any([
        form.weeks.data and int(form.weeks.data) > 0,
        form.days.data and int(form.days.data) > 0,
        form.hours.data and int(form.hours.data) > 0,
        form.minutes.data and int(form.minutes.data) > 0,
        form.seconds.data and int(form.seconds.data) > 0
    ])

    return res


class RequiredTimeInterval(object):
    """
    WTForms validator that ensures at least one time interval field has a value > 0.
    Use this with FormField(TimeBetweenCheckForm, validators=[RequiredTimeInterval()]).
    """
    def __init__(self, message=None):
        self.message = message or _l('At least one time interval (weeks, days, hours, minutes, or seconds) must be specified.')

    def __call__(self, form, field):
        if not validate_time_between_check_has_values(field.form):
            raise ValidationError(self.message)


class TimeBetweenCheckForm(Form):
    weeks = IntegerField(_l('Weeks'), validators=[validators.Optional(), validators.NumberRange(min=0, message=_l("Should contain zero or more seconds"))])
    days = IntegerField(_l('Days'), validators=[validators.Optional(), validators.NumberRange(min=0, message=_l("Should contain zero or more seconds"))])
    hours = IntegerField(_l('Hours'), validators=[validators.Optional(), validators.NumberRange(min=0, message=_l("Should contain zero or more seconds"))])
    minutes = IntegerField(_l('Minutes'), validators=[validators.Optional(), validators.NumberRange(min=0, message=_l("Should contain zero or more seconds"))])
    seconds = IntegerField(_l('Seconds'), validators=[validators.Optional(), validators.NumberRange(min=0, message=_l("Should contain zero or more seconds"))])
    # @todo add total seconds minimum validatior = minimum_seconds_recheck_time

    def __init__(self, formdata=None, obj=None, prefix="", data=None, meta=None, **kwargs):
        super().__init__(formdata, obj, prefix, data, meta, **kwargs)
        self.require_at_least_one = kwargs.get('require_at_least_one', False)
        self.require_at_least_one_message = kwargs.get('require_at_least_one_message', REQUIRE_ATLEAST_ONE_TIME_PART_MESSAGE_DEFAULT)

    def validate(self, **kwargs):
        """Custom validation that can optionally require at least one time interval."""
        # Run normal field validation first
        if not super().validate(**kwargs):
            return False

        # Apply optional "at least one" validation
        if self.require_at_least_one:
            if not validate_time_between_check_has_values(self):
                # Add error to the form's general errors (not field-specific)
                if not hasattr(self, '_formdata_errors'):
                    self._formdata_errors = []
                self._formdata_errors.append(self.require_at_least_one_message)
                return False

        return True


class EnhancedFormField(FormField):
    """
    An enhanced FormField that supports conditional validation with top-level error messages.
    Adds a 'top_errors' property for validation errors at the FormField level.
    """

    widget = LabelAfterInputTableWidget()

    def __init__(self, form_class, label=None, validators=None, separator="-",
                 conditional_field=None, conditional_message=None, conditional_test_function=None, **kwargs):
        """
        Initialize EnhancedFormField with optional conditional validation.

        :param conditional_field: Name of the field this FormField depends on (e.g. 'time_between_check_use_default')
        :param conditional_message: Error message to show when validation fails
        :param conditional_test_function: Custom function to test if FormField has valid values.
                                        Should take self.form as parameter and return True if valid.
        """
        super().__init__(form_class, label, validators, separator, **kwargs)
        self.top_errors = []
        self.conditional_field = conditional_field
        self.conditional_message = conditional_message or "At least one field must have a value when not using defaults."
        self.conditional_test_function = conditional_test_function

    def validate(self, form, extra_validators=()):
        """
        Custom validation that supports conditional logic and stores top-level errors.
        """
        self.top_errors = []

        # First run the normal FormField validation
        base_valid = super().validate(form, extra_validators)

        # Apply conditional validation if configured
        if self.conditional_field and hasattr(form, self.conditional_field):
            conditional_field_obj = getattr(form, self.conditional_field)

            # If the conditional field is False/unchecked, check if this FormField has any values
            if not conditional_field_obj.data:
                # Use custom test function if provided, otherwise use generic fallback
                if self.conditional_test_function:
                    has_any_value = self.conditional_test_function(self.form)
                else:
                    # Generic fallback - check if any field has truthy data
                    has_any_value = any(field.data for field in self.form if hasattr(field, 'data') and field.data)

                if not has_any_value:
                    self.top_errors.append(self.conditional_message)
                    base_valid = False

        return base_valid


class RequiredFormField(FormField):
    """
    A FormField that passes require_at_least_one=True to TimeBetweenCheckForm.
    Use this when you want the sub-form to always require at least one value.
    """

    widget = LabelAfterInputTableWidget()

    def __init__(self, form_class, label=None, validators=None, separator="-", **kwargs):
        super().__init__(form_class, label, validators, separator, **kwargs)

    def process(self, formdata, data=unset_value, extra_filters=None):
        if extra_filters:
            raise TypeError(
                "FormField cannot take filters, as the encapsulated"
                "data is not mutable."
            )

        if data is unset_value:
            try:
                data = self.default()
            except TypeError:
                data = self.default
            self._obj = data

        self.object_data = data

        prefix = self.name + self.separator
        # Pass require_at_least_one=True to the sub-form
        if isinstance(data, dict):
            self.form = self.form_class(formdata=formdata, prefix=prefix, require_at_least_one=True, **data)
        else:
            self.form = self.form_class(formdata=formdata, obj=data, prefix=prefix, require_at_least_one=True)

    @property
    def errors(self):
        """Include sub-form validation errors"""
        form_errors = self.form.errors
        # Add any general form errors to a special 'form' key
        if hasattr(self.form, '_formdata_errors') and self.form._formdata_errors:
            form_errors = dict(form_errors)  # Make a copy
            form_errors['form'] = self.form._formdata_errors
        return form_errors


# Separated by  key:value
class StringDictKeyValue(StringField):
    widget = widgets.TextArea()

    def _value(self):
        if self.data:
            output = ''
            for k, v in self.data.items():
                output += f"{k}: {v}\r\n"
            return output
        else:
            return ''

    # incoming data processing + validation
    def process_formdata(self, valuelist):
        self.data = {}
        errors = []
        if valuelist:
            # Remove empty strings (blank lines)
            cleaned = [line.strip() for line in valuelist[0].split("\n") if line.strip()]
            for idx, s in enumerate(cleaned, start=1):
                if ':' not in s:
                    errors.append(f"Line {idx} is missing a ':' separator.")
                    continue
                parts = s.split(':', 1)
                key = parts[0].strip()
                value = parts[1].strip()

                if not key:
                    errors.append(f"Line {idx} has an empty key.")
                if not value:
                    errors.append(f"Line {idx} has an empty value.")

                self.data[key] = value

        if errors:
            raise ValidationError("Invalid input:\n" + "\n".join(errors))

class LLMExtraHeadersField(TextAreaField):
    """Multi-line `Name: value` header field whose stored values are masked in HTML."""

    def _value(self):
        if isinstance(self.data, dict):
            from changedetectionio.llm.headers import format_extra_headers_masked
            return format_extra_headers_masked(self.data)
        if self.raw_data:
            return self.raw_data[0]
        return ''

    def process_formdata(self, valuelist):
        if not valuelist:
            # Absent from POST (e.g. partial form submissions): preserve existing stored headers.
            self.data = None
            return
        from changedetectionio.llm.headers import parse_extra_headers
        raw = valuelist[0]
        try:
            self.data = parse_extra_headers(raw)
        except ValueError as e:
            self.data = {}
            raise ValidationError(str(e))


class ValidateContentFetcherIsReady(object):
    """
    Validates that anything that looks like a regex passes as a regex
    """
    def __init__(self, message=None):
        self.message = message

    def __call__(self, form, field):
        return

# AttributeError: module 'changedetectionio.content_fetcher' has no attribute 'extra_browser_unlocked<>ASDF213r123r'
        # Better would be a radiohandler that keeps a reference to each class
        # if field.data is not None and field.data != 'system':
        #     klass = getattr(content_fetcher, field.data)
        #     some_object = klass()
        #     try:
        #         ready = some_object.is_ready()
        #
        #     except urllib3.exceptions.MaxRetryError as e:
        #         driver_url = some_object.command_executor
        #         message = field.gettext('Content fetcher \'%s\' did not respond.' % (field.data))
        #         message += '<br>' + field.gettext(
        #             'Be sure that the selenium/webdriver runner is running and accessible via network from this container/host.')
        #         message += '<br>' + field.gettext('Did you follow the instructions in the wiki?')
        #         message += '<br><br>' + field.gettext('WebDriver Host: %s' % (driver_url))
        #         message += '<br><a href="https://github.com/dgtlmoon/changedetection.io/wiki/Fetching-pages-with-WebDriver">Go here for more information</a>'
        #         message += '<br>'+field.gettext('Content fetcher did not respond properly, unable to use it.\n %s' % (str(e)))
        #
        #         raise ValidationError(message)
        #
        #     except Exception as e:
        #         message = field.gettext('Content fetcher \'%s\' did not respond properly, unable to use it.\n %s')
        #         raise ValidationError(message % (field.data, e))


class ValidateKnownContentFetcher(object):
    """The posted fetch_backend has to name a fetcher this install actually has.

    Deliberately *not* a live-preview capability check. This validator sits on the
    shared quick-add form, whose POST endpoint is also how the watch list (and tests,
    and scripts) add a watch with any legal backend - 'html_requests' included. Which
    browsers the Add-Watch page *offers* is a rendering decision (see the add_watch_ui
    blueprint's browser_config), and whether one can render a live preview is enforced
    where that matters, in /snapshot.

    Optional: no value posted means "leave it on the system default", as before.
    """

    def __init__(self, message=None):
        self.message = message

    def __call__(self, form, field):
        from flask import current_app
        from changedetectionio import content_fetchers

        if not field.data:
            return

        allowed = {'system'} | {name for name, _description in content_fetchers.available_fetchers()}
        datastore = current_app.config.get('DATASTORE')
        if datastore:
            allowed |= {value for value, _label in datastore.extra_browsers}

        if field.data not in allowed:
            logger.warning(f"Rejected unknown fetch_backend {field.data!r} - known: {sorted(allowed)}")
            raise ValidationError(self.message or gettext("Unknown fetch method."))


class ValidateNotificationBodyAndTitleWhenURLisSet(object):
    """
       Validates that they entered something in both notification title+body when the URL is set
       Due to https://github.com/dgtlmoon/changedetection.io/issues/360
       """

    def __init__(self, message=None):
        self.message = message

    def __call__(self, form, field):
        if len(field.data):
            if not len(form.notification_title.data) or not len(form.notification_body.data):
                message = field.gettext('Notification Body and Title is required when a Notification URL is used')
                raise ValidationError(message)

class ValidateAppRiseServers(object):
    """
       Validates that each URL given is compatible with AppRise
       """

    def __init__(self, message=None):
        self.message = message

    def __call__(self, form, field):
        import apprise
        from .notification.apprise_plugin.assets import apprise_asset
        from .notification.apprise_plugin.custom_handlers import apprise_http_custom_handler  # noqa: F401
        from changedetectionio.jinja2_custom import render as jinja_render

        apobj = apprise.Apprise(asset=apprise_asset)

        for server_url in field.data:
            generic_notification_context_data = NotificationContextData()
            # Make sure something is atleast in all those regular token fields
            generic_notification_context_data.set_random_for_validation()

            url = jinja_render(template_str=server_url.strip(), **generic_notification_context_data).strip()
            if url.startswith("#"):
                continue

            if not apobj.add(url):
                message = field.gettext('\'%s\' is not a valid AppRise URL.' % (url))
                raise ValidationError(message)

class ValidateJinja2Template(object):
    """
    Validates that a {token} is from a valid set
    """
    def __call__(self, form, field):
        from changedetectionio.jinja2_custom import safe_jinja
        from jinja2 import TemplateSyntaxError, UndefinedError
        import jinja2.exceptions

        # Might be a list of text, or might be just text (like from the apprise url list)
        joined_data = ' '.join(map(str, field.data)) if isinstance(field.data, list) else f"{field.data}"

        try:
            # Add notification tokens for validation
            static_token_placeholders = NotificationContextData()
            static_token_placeholders.set_random_for_validation()
            tokens = dict(static_token_placeholders)
            if hasattr(field, 'extra_notification_tokens'):
                tokens.update(field.extra_notification_tokens)

            # With the limits a render has when it is used, a template that would never finish is not saved
            safe_jinja.render(joined_data, **tokens)
            # Check for undeclared variables
            undefined = ", ".join(sorted(safe_jinja.find_undeclared(joined_data, tokens)))
        except TemplateSyntaxError as e:
            raise ValidationError(f"This is not a valid Jinja2 template: {e}") from e
        except UndefinedError as e:
            raise ValidationError(f"A variable or function is not defined: {e}") from e
        except jinja2.exceptions.SecurityError as e:
            raise ValidationError(f"This is not a valid Jinja2 template: {e}") from e

        if undefined:
            raise ValidationError(
                f"The following tokens used in the notification are not valid: {undefined}"
            )

class validateURL(object):

    """
       Flask wtform validators wont work with basic auth
    """

    def __init__(self, message=None):
        self.message = message

    def __call__(self, form, field):
        # This should raise a ValidationError() or not
        validate_url(field.data)


def validate_url(test_url):
    from changedetectionio.validate_url import is_safe_valid_url
    if not is_safe_valid_url(test_url):
        # This should be wtforms.validators.
        raise ValidationError('Watch protocol is not permitted or invalid URL format')


class validateLLMApiBaseSafe(object):
    """Block private/loopback/reserved api_base values (SSRF) unless the operator
    has opted in via ALLOW_IANA_RESTRICTED_ADDRESSES=true."""

    def __call__(self, form, field):
        from changedetectionio.validate_url import is_llm_api_base_safe
        ok, reason = is_llm_api_base_safe(field.data)
        if not ok:
            raise ValidationError(reason)


class ValidateSinglePythonRegexString(object):
    def __init__(self, message=None):
        self.message = message

    def __call__(self, form, field):
        # Same engine and length limit as where it is run, see Watch.extract_regex_from_all_history()
        import regex as regex_lib
        from changedetectionio.model.Watch import model as watch_model

        pattern = field.data or ''
        if len(pattern) > watch_model.FIND_CHANGE_MAX_PATTERN:
            raise ValidationError(gettext('RegEx is too long, at most %(max)s characters.', max=watch_model.FIND_CHANGE_MAX_PATTERN))

        try:
            regex_lib.compile(pattern)
        except regex_lib.error:
            message = field.gettext('RegEx \'%s\' is not a valid regular expression.')
            raise ValidationError(message % (field.data))


class ValidateListRegex(object):
    """
    Validates that anything that looks like a regex passes as a regex
    """
    def __init__(self, message=None):
        self.message = message

    def __call__(self, form, field):

        for line in field.data:
            if re.search(html_tools.PERL_STYLE_REGEX, line, re.IGNORECASE):
                try:
                    regex = html_tools.perl_style_slash_enclosed_regex_to_options(line)
                    re.compile(regex)
                except re.error:
                    message = field.gettext('RegEx \'%s\' is not a valid regular expression.')
                    raise ValidationError(message % (line))


class ValidateCSSJSONXPATHInput(object):
    """
    Filter validation
    @todo CSS validator ;)
    """

    def __init__(self, message=None, allow_xpath=True, allow_json=True):
        self.message = message
        self.allow_xpath = allow_xpath
        self.allow_json = allow_json

    def __call__(self, form, field):

        if isinstance(field.data, str):
            data = [field.data]
        else:
            data = field.data

        for line in data:
        # Nothing to see here
            if not len(line.strip()):
                return

            # Does it look like XPath?
            if line.strip()[0] == '/' or line.strip().startswith('xpath:'):
                if not self.allow_xpath:
                    raise ValidationError("XPath not permitted in this field!")
                from lxml import etree, html
                import elementpath
                from changedetectionio.html_tools import get_safe_xpath3_parser, lxml_guard, lxml_html_parser, \
                    XPATH_CODEPOINT_COLLATION
                line = line.replace('xpath:', '')

                try:
                    # Runs on a Flask request thread - must share the worker's lxml lock.
                    with lxml_guard():
                        tree = html.fromstring("<html></html>", parser=lxml_html_parser())
                        # Same collation the filter will actually run under, so validation
                        # cannot accept an expression that then behaves differently at check time.
                        elementpath.select(tree, line.strip(), parser=get_safe_xpath3_parser(),
                                           default_collation=XPATH_CODEPOINT_COLLATION)
                except elementpath.ElementPathError as e:
                    message = field.gettext('\'%(expression)s\' is not a valid XPath expression. (%(error)s)')
                    raise ValidationError(message % {'expression': line, 'error': str(e)})
                except:
                    raise ValidationError("A system-error occurred when validating your XPath expression")

            if line.strip().startswith('xpath1:'):
                if not self.allow_xpath:
                    raise ValidationError("XPath not permitted in this field!")
                from lxml import etree, html
                from changedetectionio.html_tools import lxml_guard, lxml_html_parser
                line = re.sub(r'^xpath1:', '', line)

                try:
                    # Runs on a Flask request thread - must share the worker's lxml lock.
                    with lxml_guard():
                        tree = html.fromstring("<html></html>", parser=lxml_html_parser())
                        tree.xpath(line.strip())
                except etree.XPathEvalError as e:
                    message = field.gettext('\'%(expression)s\' is not a valid XPath expression. (%(error)s)')
                    raise ValidationError(message % {'expression': line, 'error': str(e)})
                except:
                    raise ValidationError("A system-error occurred when validating your XPath expression")

            if 'json:' in line:
                if not self.allow_json:
                    raise ValidationError("JSONPath not permitted in this field!")

                from jsonpath_ng.exceptions import (
                    JsonPathLexerError,
                    JsonPathParserError,
                )
                from jsonpath_ng.ext import parse

                input = line.replace('json:', '')

                try:
                    parse(input)
                except (JsonPathParserError, JsonPathLexerError) as e:
                    message = field.gettext('\'%(expression)s\' is not a valid JSONPath expression. (%(error)s)')
                    raise ValidationError(message % {'expression': input, 'error': str(e)})
                except:
                    raise ValidationError("A system-error occurred when validating your JSONPath expression")

                # Re #265 - maybe in the future fetch the page and offer a
                # warning/notice that its possible the rule doesnt yet match anything?
                if not self.allow_json:
                    raise ValidationError("jq not permitted in this field!")

            if 'jq:' in line:
                try:
                    import jq
                except ModuleNotFoundError:
                    # `jq` requires full compilation in windows and so isn't generally available
                    raise ValidationError("jq not support not found")

                from changedetectionio.html_tools import validate_jq_expression
                input = line.replace('jq:', '')

                try:
                    validate_jq_expression(input)
                    jq.compile(input)
                except (ValueError) as e:
                    message = field.gettext('\'%(expression)s\' is not a valid jq expression. (%(error)s)')
                    raise ValidationError(message % {'expression': input, 'error': str(e)})
                except:
                    raise ValidationError("A system-error occurred when validating your jq expression")

class ValidateSimpleURL:
    """Validate that the value can be parsed by urllib.parse.urlparse() and has a scheme/netloc."""
    def __init__(self, message=None):
        self.message = message or "Invalid URL."

    def __call__(self, form, field):
        data = (field.data or "").strip()
        if not data:
            return  # empty is OK — pair with validators.Optional()
        from urllib.parse import urlparse

        parsed = urlparse(data)
        if not parsed.scheme or not parsed.netloc:
            raise ValidationError(self.message)

class ValidateStartsWithRegex(object):
    def __init__(self, regex, *, flags=0, message=None, allow_empty=True, split_lines=True):
        # compile with given flags (we’ll pass re.IGNORECASE below)
        self.pattern = re.compile(regex, flags) if isinstance(regex, str) else regex
        self.message = message
        self.allow_empty = allow_empty
        self.split_lines = split_lines

    def __call__(self, form, field):
        data = field.data
        if not data:
            return

        # normalize into list of lines
        if isinstance(data, str) and self.split_lines:
            lines = data.splitlines()
        elif isinstance(data, (list, tuple)):
            lines = data
        else:
            lines = [data]

        for line in lines:
            stripped = line.strip()
            if not stripped:
                if self.allow_empty:
                    continue
                raise ValidationError(self.message or _l("Empty value not allowed."))
            if not self.pattern.match(stripped):
                raise ValidationError(self.message or _l("Invalid value."))

def visual_browser_choices():
    """Browsers that can render the Add-Watch live preview, as RadioField choices.

    Lazy import (the add_watch_ui blueprint imports this module) and empty outside an
    app context, because WTForms evaluates a choices callable on field construction.
    """
    from flask import current_app, has_app_context
    from changedetectionio.blueprint.add_watch_ui import browser_config

    if not has_app_context():
        return []
    datastore = current_app.config.get('DATASTORE')
    return browser_config.radio_choices(datastore) if datastore else []


class SavesWatchMixin:
    """For a form that saves a watch: once its fields are valid, core and the plugins are asked whether the watch can be
    saved like this (watch_validate hook). What they say is in form.form_errors, and the page shows the form again with
    everything that was entered."""
    # Set by the view. Without a datastore nothing is asked: a group's page uses a watch's form too
    saves_watch_in = None
    # The watch that is edited, None for a new one
    saves_watch_uuid = None
    # What goes in the watch from elsewhere than a field of this form
    other_watch_values = {}
    # Fields that are not saved in the watch
    not_in_watch = ()

    def _watch_can_be_saved(self):
        if not self.saves_watch_in:
            return True
        from changedetectionio.pluggy_interface import validate_watch
        changes = {name: field.data for name, field in self._fields.items()
                   if name not in self.not_in_watch and not isinstance(field, SubmitField)}
        # Names to the uuids of the groups there are. One that is new is not created for this, it decides nothing yet
        tags = changes.get('tags') or ''
        changes['tags'] = tags if isinstance(tags, list) else self.saves_watch_in.existing_tag_uuids_in(tags)
        self.form_errors = validate_watch(self.saves_watch_in, {**changes, **self.other_watch_values}, uuid=self.saves_watch_uuid)
        return not self.form_errors


class quickWatchForm(SavesWatchMixin, Form):
    def validate(self, **kwargs):
        return super().validate(**kwargs) and self._watch_can_be_saved()

    url = StringField('URL', validators=[validateURL()])
    tags = StringTagUUIDAutocompleteChip(_l('Group tag'), validators=[validators.Optional()])
    # 'button' context: the action ("watch this page"), not the noun ("a watch") that other screens translate
    watch_submit_button = SubmitField(lazy_pgettext('button', 'Watch'), render_kw={"class": "pure-button pure-button-primary"})
    processor = RadioField(_l('Processor'), choices=lambda: processors.available_processors(), default=processors.get_default_processor)
    # Only the Add-Watch page renders this; the watch-list quick-add posts nothing, which
    # leaves the new watch on 'system' exactly as before.
    #
    # A radio list rather than a dropdown: fetcher descriptions run long (they include the
    # driver URL) and a wrapping label reads fine in a narrow pane, where a <select> would
    # either overflow or need truncating.
    #
    # choices is only what the Add-Watch page *offers* (browsers that can render a live
    # preview), so validate_choice has to stay off: this same endpoint legitimately receives
    # any installed backend from the watch-list quick-add, and pre_validate() would reject
    # e.g. 'html_requests' for not being in the offered list.
    fetch_backend = RadioField(_l('Browser'),
                               choices=visual_browser_choices,
                               validate_choice=False,
                               validators=[ValidateKnownContentFetcher()])
    edit_and_watch_submit_button = SubmitField(_l('Edit > Watch'), render_kw={"class": "pure-button pure-button-primary"})


# Apprise notification fields, common to a single watch and the global
# /settings/notifications page (NOT the main /settings page, which no longer
# renders them - a hidden field there can fail validation with no visible error, see #4554)
class commonNotificationSettingsForm(Form):
    def __init__(self, formdata=None, obj=None, prefix="", data=None, meta=None, **kwargs):
        super().__init__(formdata, obj, prefix, data, meta, **kwargs)
        extra = kwargs.get('extra_notification_tokens', {})
        self.notification_body.extra_notification_tokens = extra
        self.notification_title.extra_notification_tokens = extra
        self.notification_urls.extra_notification_tokens = extra

    notification_urls = StringListField(_l('Notification URL List'),
                                        validators=[validators.Optional(), ValidateAppRiseServers(), ValidateJinja2Template()])
    notification_title = StringField(_l('Notification Title'),
                                     default='ChangeDetection.io Notification - {{ watch_url }}',
                                     validators=[validators.Optional(), ValidateJinja2Template()])
    notification_body = TextAreaField(_l('Notification Body'),
                                      default='{{ watch_url }} had a change.',
                                      validators=[validators.Optional(), ValidateJinja2Template()])
    notification_format = SelectField(_l('Notification format'),
                                      choices=list(valid_notification_formats.items()))


# Common to a single watch and the global settings
class commonSettingsForm(Form):
    from . import processors

    def __init__(self, formdata=None, obj=None, prefix="", data=None, meta=None, **kwargs):
        super().__init__(formdata, obj, prefix, data, meta, **kwargs)

    fetch_backend = RadioField(_l('Fetch Method'), choices=content_fetchers.available_fetchers(), widget=FetcherRadioWidget(), validators=[ValidateContentFetcherIsReady()])
    processor = RadioField( label=_l("Processor - What do you want to achieve?"), choices=lambda: processors.available_processors(), default=processors.get_default_processor)
    scheduler_timezone_default = StringField(_l("Default timezone for watch check scheduler"), render_kw={"list": "timezones"}, validators=[validateTimeZoneName()])
    webdriver_delay = IntegerField(_l('Wait seconds before extracting text'), validators=[validators.Optional(), validators.NumberRange(min=1, message=_l("Should contain one or more seconds"))])

# Not true anymore but keep the validate_ hook for future use, we convert color tags
#    def validate_notification_urls(self, field):
#        """Validate that HTML Color format is not used with Telegram"""
#        if self.notification_format.data == 'HTML Color' and field.data:
#            for url in field.data:
#                if url and ('tgram://' in url or 'discord://' in url or 'discord.com/api/webhooks' in url):
#                    raise ValidationError('HTML Color format is not supported by Telegram and Discord. Please choose another Notification Format (Plain Text, HTML, or Markdown to HTML).')


# Standalone form for the /settings/notifications/apprise page. Holds only the
# global apprise-notification fields (the macro
# `notification_part_render_common_settings_form` in _common_fields.html expects
# these exact field names) plus base_url, which powers the {{base_url}} token
# in notification templates.
#
# This is intentionally not a sub-form of globalSettingsForm — the notifications
# page POSTs to its own route so the broader settings form's validators (worker
# count, RSS limits, etc.) don't run when the user only wants to tweak alerts.
#
# Named for the backend (apprise) on purpose: future backends (simple_email,
# webhook, etc.) will land as their own forms next to this one.
class globalSettingsAppriseNotificationForm(commonNotificationSettingsForm):
    # 'System default' only makes sense per-watch (it means "use this global value")
    notification_format = SelectField(_l('Notification format'),
                                      choices=[(k, v) for k, v in valid_notification_formats.items()
                                               if k != USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH])
    base_url = StringField(_l('Notification base URL override'),
                           validators=[validators.Optional()],
                           render_kw={"placeholder": os.getenv('BASE_URL', _l('Not set'))})
    # Error alerts (filter not found, browser step failed), see notification_service.error_notification_senders()
    notification_errors_urls = StringListField(_l('Notification URL List'),
                                               validators=[validators.Optional(), ValidateAppRiseServers()])
    save_button = SubmitField(_l('Save'), render_kw={"class": "pure-button pure-button-primary"})


class importForm(Form):
    processor = RadioField(_l('Processor'), choices=lambda: processors.available_processors(), default=processors.get_default_processor)
    urls = TextAreaField(_l('URLs'))
    sitemap_groups = StringTagUUIDAutocompleteChip(_l('Group tag'), [validators.Optional()], default='')
    sitemap_url = StringField(_l('Sitemap XML URL'), filters=[lambda x: x.strip() if x else x])
    sitemap_only_urls = StringField(_l('Only URLs containing'), filters=[lambda x: x.strip() if x else x])
    sitemap_xml = TextAreaField(_l('Sitemap XML'))
    xlsx_file = FileField(_l('Upload .xlsx file'), validators=[FileAllowed(['xlsx'], _l('Must be .xlsx file!'))])
    file_mapping = SelectField(_l('File mapping'), [validators.DataRequired()], choices={('wachete', 'Wachete mapping'), ('custom','Custom mapping')})

class SingleBrowserStep(Form):

    operation = SelectField(_l('Operation'), [validators.Optional()], choices=browser_step_ui_config.keys())

    # maybe better to set some <script>var..
    selector = StringField(_l('Selector'), [validators.Optional()], render_kw={"placeholder": _l("CSS or xPath selector")})
    optional_value = StringField(_l('value'), [validators.Optional()], render_kw={"placeholder": _l("Value")})
#   @todo move to JS? ajax fetch new field?
#    remove_button = SubmitField(_l('-'), render_kw={"type": "button", "class": "pure-button pure-button-primary", 'title': 'Remove'})
#    add_button = SubmitField(_l('+'), render_kw={"type": "button", "class": "pure-button pure-button-primary", 'title': 'Add new step after'})

class processor_text_json_diff_form(SavesWatchMixin, commonSettingsForm, commonNotificationSettingsForm):

    url = StringField(_l('Web Page URL'), validators=[validateURL()])
    link_to_open = StringField(_l('Open Link Override'), validators=[validators.Optional(), validateURL()], default='')
    tags = StringTagUUIDAutocompleteChip(_l('Group Tag'), [validators.Optional()], default='')

    time_between_check = EnhancedFormField(
        TimeBetweenCheckForm,
        label=_l('Time Between Check'),
        conditional_field='time_between_check_use_default',
        conditional_message=REQUIRE_ATLEAST_ONE_TIME_PART_WHEN_NOT_GLOBAL_DEFAULT,
        conditional_test_function=validate_time_between_check_has_values
    )

    time_schedule_limit = FormField(ScheduleLimitForm)

    time_between_check_use_default = BooleanField(_l('Use the system default instead'), default=False)

    llm_intent = TextAreaField(_l('AI Change Intent - Notify me when..'), validators=[validators.Optional(), validators.Length(max=2000)],
                               render_kw={"rows": "5", "placeholder": LLM_INTENT_WATCH_PLACEHOLDER})

    llm_change_summary = TextAreaField(_l('AI Change Summary'), validators=[validators.Optional(), validators.Length(max=2000)],
                               render_kw={"rows": "5", "placeholder": DEFAULT_CHANGE_SUMMARY_PROMPT},
                               default='')

    llm_change_summary_mode = RadioField(
        _l('Change Summary prompt - Append or Replace the default?'),
        choices=[
            (LLM_PROMPT_MODE_REPLACE, _l('Replace the inherited prompt')),
            (LLM_PROMPT_MODE_APPEND,  _l('Append to the inherited prompt')),
        ],
        default=LLM_PROMPT_MODE_REPLACE,
    )
    # @NOTE! In the near future you should be able to select which LLM profile *OR* "off"/None for this watch/group
    #        For now we use the 'future' field naming but keep the functionality simple.
    llm_backend_profile = BooleanField(_l('AI enabled for this watch?'), default=True)

    include_filters = StringListField(_l('CSS/JSONPath/JQ/XPath Filters'), [ValidateCSSJSONXPATHInput()], default='')

    subtractive_selectors = StringListField(_l('Remove elements'), [ValidateCSSJSONXPATHInput(allow_json=False)])

    extract_lines_containing = StringListField(_l('Extract lines containing'), [validators.Optional()])
    extract_text = StringListField(_l('Extract text'), [ValidateListRegex()])

    title = StringField(_l('Title'), default='')

    ignore_text = StringListField(_l('Ignore lines containing'), [ValidateListRegex()])
    headers = StringDictKeyValue('Request headers')
    body = TextAreaField(_l('Request body'), [validators.Optional()])
    method = SelectField(_l('Request method'), choices=valid_method, default=default_method)
    ignore_status_codes = BooleanField(_l('Ignore status codes (process non-2xx status codes as normal)'), default=False)
    check_unique_lines = BooleanField(_l('Only trigger when unique lines appear in all history'), default=False)
    remove_duplicate_lines = BooleanField(_l('Remove duplicate lines of text'), default=False)
    sort_text_alphabetically =  BooleanField(_l('Sort text alphabetically'), default=False)
    strip_ignored_lines = TernaryNoneBooleanField(_l('Strip ignored lines'), default=None)
    render_anchor_tag_content = TernaryNoneBooleanField(_l('Render anchor tag content'), default=None)
    trim_text_whitespace = BooleanField(_l('Trim whitespace before and after text'), default=False)

    filter_text_added = BooleanField(_l('Added lines'), default=True)
    filter_text_replaced = BooleanField(_l('Replaced/changed lines'), default=True)
    filter_text_removed = BooleanField(_l('Removed lines'), default=True)

    trigger_text = StringListField(_l('Keyword triggers - Trigger/wait for text'), [validators.Optional(), ValidateListRegex()])
    browser_steps = FieldList(FormField(SingleBrowserStep), min_entries=10)
    text_should_not_be_present = StringListField(_l('Block change-detection while text matches'), [validators.Optional(), ValidateListRegex()])
    webdriver_js_execute_code = TextAreaField(_l('Execute JavaScript before change detection'), render_kw={"rows": "5"}, validators=[validators.Optional()])

    save_button = SubmitField(_l('Save'), render_kw={"class": "pure-button pure-button-primary"})

    proxy = RadioField(_l('Proxy'))
    # filter_failure_notification_send @todo make ternary
    filter_failure_notification_send = BooleanField(_l('Send a notification when the filter can no longer be found on the page'), default=False)
    notification_muted = TernaryNoneBooleanField(_l('Notifications'), default=None, yes_text=_l("Muted"), no_text=_l("On"))
    notification_screenshot = BooleanField(_l('Attach screenshot to notification (where possible)'), default=False)

    # TRANSLATORS: Label for the setting combining condition rules with AND/OR. Noun; not the verb 'to match'.
    conditions_match_logic = RadioField(lazy_pgettext('condition', 'Match'), choices=[('ALL', _l('Match all of the following')),('ANY', _l('Match any of the following'))], default='ALL')
    conditions = FieldList(FormField(ConditionFormRow), min_entries=1)  # Add rule logic here
    use_page_title_in_list = TernaryNoneBooleanField(_l('Use page <title> in list'), default=None)

    history_snapshot_max_length = IntegerField(_l('Number of history items per watch to keep'), render_kw={"style": "width: 5em;"}, validators=[validators.Optional(), validators.NumberRange(min=2)])

    def extra_tab_content(self):
        return None

    def extra_form_template(self):
        # Template name (on the Flask loader) for the processor's extra tab, rendered with render_template()
        # so its text is translatable. Preferred over extra_form_content().
        return None

    def extra_form_content(self):
        # Legacy: raw Jinja2 source for the extra tab, kept for third-party processor plugins.
        # Text in a Python string is never extracted by Babel, use extra_form_template() instead.
        return None

    def validate(self, **kwargs):
        if not super().validate():
            return False

        result = True

        # Fail form validation when a body is set for a GET
        if self.method.data == 'GET' and self.body.data:
            self.body.errors.append(gettext('Body must be empty when Request Method is set to GET'))
            result = False

        # Jinja2 templates in the URL, "Link to Open", body and headers - shared with the API
        from changedetectionio.jinja2_custom.validate import validate_jinja2_fields
        jinja2_errors = validate_jinja2_fields(url=self.url.data,
                                               link_to_open=self.link_to_open.data,
                                               body=self.body.data,
                                               headers=self.headers.data)
        for field_name, error in jinja2_errors.items():
            getattr(self, field_name).errors.append(error)
            result = False

        return result and self._watch_can_be_saved()

    def __init__(
            self,
            formdata=None,
            obj=None,
            prefix="",
            data=None,
            meta=None,
            **kwargs,
    ):
        super().__init__(formdata, obj, prefix, data, meta, **kwargs)
        if kwargs and kwargs.get('default_system_settings'):
            default_tz = kwargs.get('default_system_settings').get('application', {}).get('scheduler_timezone_default')
            if default_tz:
                self.time_schedule_limit.form.timezone.render_kw['placeholder'] = default_tz



class SingleExtraProxy(Form):
    # maybe better to set some <script>var..
    proxy_name = StringField(_l('Name'), [validators.Optional()], render_kw={"placeholder": _l("Name")})
    proxy_url = StringField(_l('Proxy URL'), [
        validators.Optional(),
        ValidateStartsWithRegex(
            regex=r'^(https?|socks5)://',  # ✅ main pattern
            flags=re.IGNORECASE,  # ✅ makes it case-insensitive
            message=_l('Proxy URLs must start with http://, https:// or socks5://'),
        ),
        ValidateSimpleURL()
    ], render_kw={"placeholder": "socks5:// or regular proxy http://user:pass@...:3128", "size":50})

class SingleExtraBrowser(Form):
    browser_name = StringField(_l('Name'), [validators.Optional()], render_kw={"placeholder": _l("Name")})
    browser_connection_url = StringField(_l('Browser connection URL'), [
        validators.Optional(),
        ValidateStartsWithRegex(
            regex=r'^(wss?|ws)://',
            flags=re.IGNORECASE,
            message=_l('Browser URLs must start with wss:// or ws://')
        ),
        ValidateSimpleURL()
    ], render_kw={"placeholder": "wss://brightdata... wss://oxylabs etc", "size":50})

class DefaultUAInputForm(Form):
    html_requests = StringField(_l('Plaintext requests'), validators=[validators.Optional()], render_kw={"placeholder": "<default>"})
    if os.getenv("PLAYWRIGHT_DRIVER_URL") or os.getenv("WEBDRIVER_URL"):
        html_webdriver = StringField(_l('Chrome requests'), validators=[validators.Optional()], render_kw={"placeholder": "<default>"})

# datastore.data['settings']['requests']..
class globalSettingsRequestForm(Form):
    time_between_check = RequiredFormField(TimeBetweenCheckForm, label=_l('Time Between Check'))
    time_schedule_limit = FormField(ScheduleLimitForm)
    proxy = RadioField(_l('Default proxy'))
    jitter_seconds = IntegerField(_l('Random jitter seconds ± check'),
                                  render_kw={"style": "width: 5em;"},
                                  validators=[validators.NumberRange(min=0, message=_l("Should contain zero or more seconds"))])
    
    workers = IntegerField(_l('Number of fetch workers'),
                          render_kw={"style": "width: 5em;"},
                          validators=[validators.NumberRange(min=1, max=50,
                                                             message=_l("Should be between 1 and 50"))])

    timeout = IntegerField(_l('Requests timeout in seconds'),
                           render_kw={"style": "width: 5em;"},
                           validators=[validators.NumberRange(min=1, max=999,
                                                              message=_l("Should be between 1 and 999"))])

    extra_proxies = FieldList(FormField(SingleExtraProxy), min_entries=5)
    extra_browsers = FieldList(FormField(SingleExtraBrowser), min_entries=5)

    default_ua = FormField(DefaultUAInputForm, label=_l("Default User-Agent overrides"))

    def validate_extra_proxies(self, extra_validators=None):
        for e in self.data['extra_proxies']:
            if e.get('proxy_name') or e.get('proxy_url'):
                if not e.get('proxy_name','').strip() or not e.get('proxy_url','').strip():
                    self.extra_proxies.errors.append(gettext('Both a name, and a Proxy URL is required.'))
                    return False
        self._refuse_new_private_addresses('extra_proxies', 'proxy_url', 'is_settings_proxy_url_allowed')

    def validate_extra_browsers(self, extra_validators=None):
        self._refuse_new_private_addresses('extra_browsers', 'browser_connection_url', 'is_settings_browser_url_allowed')

    def _refuse_new_private_addresses(self, fieldname, url_key, check_name):
        """A proxy/browser that is added or changed may not be at a private address (unless that is allowed).
        One that was already saved is left alone here so the rest of the settings can still be saved, it is
        refused when a check tries to use it."""
        from flask import current_app
        from changedetectionio import validate_url

        datastore = current_app.config.get('DATASTORE')
        saved = datastore.data['settings']['requests'].get(fieldname) or [] if datastore else []
        already_saved = {(e.get(url_key) or '').strip() for e in saved}
        for entry in getattr(self, fieldname).entries:
            url_field = getattr(entry.form, url_key)
            url = (url_field.data or '').strip()
            if not url or url in already_saved:
                continue
            ok, reason = getattr(validate_url, check_name)(url)
            if not ok:
                # On the URL's own field, that is where the page shows the errors of these lists
                url_field.errors = list(url_field.errors) + [reason]
                raise ValidationError(reason)

class globalSettingsApplicationUIForm(Form):
    open_diff_in_new_tab = BooleanField(_l("Open 'History' page in a new tab"), default=True, validators=[validators.Optional()])
    socket_io_enabled = BooleanField(_l('Realtime UI Updates Enabled'), default=True, validators=[validators.Optional()])
    favicons_enabled = BooleanField(_l('Favicons Enabled'), default=True, validators=[validators.Optional()])
    pin_new_until_checked = BooleanField(_l('Pin new items until they are checked the first time'), default=False, validators=[validators.Optional()])
    use_page_title_in_list = BooleanField(_l('Use page <title> in watch overview list')) #BooleanField=True
    use_share_watch = BooleanField(_l('Enable watch "sharing"'))
    timeago_format = SelectField(_l('Relative time format'),
                                 choices=[('long', _l('Long (1 minute ago)')), ('short', _l('Short (1m ago)'))],
                                 default='long', validators=[validators.Optional()])
    # Not a checkbox: "Default" leaves the choice to whatever sets the look of the page, and is on without a skin
    watchlist_status_column = SelectField(_l('Status column'),
                                          choices=[('', _l('Default')), ('on', _l('On')), ('off', _l('Off'))],
                                          default='', validators=[validators.Optional()])
    sidebar_mode = SelectField(_l('Navigation sidebar'),
                               choices=MENU_SIDEBAR_ACTIONMODES,
                               default=MENU_SIDEBAR_ACTIONMODES_DEFAULT, validators=[validators.Optional()])
    # Which way the page runs, see flask_app.page_direction
    text_direction = SelectField(_l('Text direction'),
                                 choices=[('auto', _l('Auto')), ('ltr', _l('Left to right')), ('rtl', _l('Right to left'))],
                                 default='auto', validators=[validators.Optional()])
    # The installed skins are added by the settings view, see changedetectionio/skins
    skin = SelectField(_l('Skin'), choices=[('', _l('Default'))], default='', validators=[validators.Optional()])

# datastore.data['settings']['application']..
class globalSettingsApplicationForm(commonSettingsForm):

    api_access_token_enabled = BooleanField(_l('API access token security check enabled'), default=True, validators=[validators.Optional()])
    empty_pages_are_a_change =  BooleanField(_l('Treat empty pages as a change?'), default=False)
    fetch_backend = RadioField(_l('Fetch Method'), default="html_requests", choices=content_fetchers.available_fetchers(), widget=FetcherRadioWidget(), validators=[ValidateContentFetcherIsReady()])
    global_ignore_text = StringListField(_l('Ignore Text'), [ValidateListRegex()])
    global_subtractive_selectors = StringListField(_l('Remove elements'), [ValidateCSSJSONXPATHInput(allow_json=False)])
    ignore_whitespace = BooleanField(_l('Ignore whitespace'))

    # Screenshot comparison settings
    min_change_percentage = FloatField(
        _l('Screenshot: Minimum Change Percentage'),
        validators=[
            validators.Optional(),
            validators.NumberRange(min=0.0, max=100.0, message=_l('Must be between 0 and 100'))
        ],
        default=0.1,
        render_kw={"placeholder": "0.1", "style": "width: 8em;"}
    )

    password = SaltyPasswordField(_l('Password'), render_kw={"autocomplete": "new-password"})
    pager_size = IntegerField(_l('Pager size'),
                              render_kw={"style": "width: 5em;"},
                              validators=[validators.NumberRange(min=0,
                                                                 message=_l("Should be atleast zero (disabled)"))])

    rss_content_format = SelectField(_l('RSS Content format'), choices=list(RSS_FORMAT_TYPES.items()))
    rss_template_type = SelectField(_l('RSS <description> body built from'), choices=list(RSS_TEMPLATE_TYPE_OPTIONS.items()))
    rss_template_override = TextAreaField(_l('RSS "System default" template override'), render_kw={"rows": "5", "placeholder": RSS_TEMPLATE_HTML_DEFAULT}, validators=[validators.Optional(), ValidateJinja2Template()])

    removepassword_button = SubmitField(_l('Remove password'), render_kw={"class": "pure-button pure-button-primary"})
    render_anchor_tag_content = BooleanField(_l('Render anchor tag content'), default=False)
    shared_diff_access = BooleanField(_l('Allow anonymous access to watch history page when password is enabled'), default=False, validators=[validators.Optional()])
    strip_ignored_lines = BooleanField(_l('Strip ignored lines'))
    rss_hide_muted_watches = BooleanField(_l('Hide muted watches from RSS feed'), default=True,
                                      validators=[validators.Optional()])

    rss_reader_mode = BooleanField(_l('Enable RSS reader mode '), default=False, validators=[validators.Optional()])
    rss_diff_length = IntegerField(label=_l('Number of changes to show in watch RSS feed'),
                                   render_kw={"style": "width: 5em;"},
                                   validators=[validators.NumberRange(min=0, message=_l("Should contain zero or more attempts"))])

    filter_failure_notification_threshold_attempts = IntegerField(_l('Number of times the filter can be missing before sending a notification'),
                                                                  render_kw={"style": "width: 5em;"},
                                                                  validators=[validators.NumberRange(min=0,
                                                                                                     message=_l("Should contain zero or more attempts"))])

    history_snapshot_max_length = IntegerField(_l('Number of history items per watch to keep'), render_kw={"style": "width: 5em;"}, validators=[validators.Optional(), validators.NumberRange(min=2)])
    ui = FormField(globalSettingsApplicationUIForm)


class globalSettingsLLMForm(Form):
    """
    LLM / AI provider settings — stored under datastore['settings']['application']['llm'].

    Uses litellm under the hood, so the model string encodes both the provider and model.
    No separate provider dropdown needed — litellm routes automatically:
      gpt-4o-mini                           → OpenAI
      claude-3-5-haiku-20251001             → Anthropic
      ollama/llama3.2                       → Ollama
      openrouter/google/gemma-3-12b-it:free → OpenRouter (free tier)
      gemini/gemini-2.0-flash               → Google Gemini
      azure/gpt-4o                          → Azure OpenAI
    """
    model = StringField(
        _l('Model'),
        validators=[validators.Optional()],
        render_kw={"placeholder": "gpt-4o-mini", "style": "width: 24em;"},
    )
    api_key = PasswordField(
        _l('API Key'),
        validators=[validators.Optional()],
        render_kw={
            # NOT "off": Chrome deliberately ignores autocomplete="off" on type=password,
            # so the browser's saved site password was being prefilled here. This field
            # renders blank precisely so that submitting it untouched PRESERVES the stored
            # key - a prefilled value therefore silently overwrote a working API key on the
            # next Save. "new-password" is the value Chrome honours; the data-* attributes
            # ask 1Password and LastPass to keep out of it too.
            "autocomplete": "new-password",
            "data-1p-ignore": "true",
            "data-lpignore": "true",
            "data-form-type": "other",
            # Belt and braces, for when no key is stored yet and the field is editable
            # (once one IS stored the template disables it outright). Chrome will not
            # autofill a readonly input, and global-settings.js drops the attribute the
            # moment the field is focused or clicked. readonly rather than disabled here,
            # because a disabled input is not submitted and the key could never be set.
            "readonly": True,
            "data-unlock-on-interact": "1",
            "style": "width: 24em;",
        },
    )
    api_base = StringField(
        _l('API Base URL'),
        validators=[validators.Optional(), validateLLMApiBaseSafe()],
        render_kw={
            "placeholder": "http://localhost:11434  (Ollama / custom endpoints only)",
            "style": "width: 24em;",
        },
    )
    # Persisted by the Provider dropdown JS — lets the backend distinguish a self-hosted
    # OpenAI-compatible endpoint (vLLM, LM Studio, llama.cpp) from cloud OpenAI, so we can
    # apply reasoning-friendly token caps only when the user opted in.
    provider_kind = HiddenField(
        validators=[validators.Optional()],
        default='',
    )
    # Multiplier applied to LLM max_tokens caps when provider_kind is 'ollama' or
    # 'openai_compatible' — endpoints that commonly serve reasoning models (Qwen3,
    # DeepSeek-R1, Gemma 3, etc.) which emit chain-of-thought into
    # message.reasoning_content before the final answer lands in message.content.
    # Cloud providers with non-reasoning defaults (OpenAI, Anthropic, Gemini,
    # OpenRouter) stay on the original tight caps so existing users see no
    # behavior or cost change. Users on paid Ollama / openai_compatible endpoints
    # who care about cost can dial this down to 1x.
    local_token_multiplier = IntegerField(
        _l('Token multiplier for local reasoning models'),
        validators=[validators.Optional(), validators.NumberRange(min=1, max=20)],
        default=5,
        render_kw={"placeholder": "5", "style": "width: 6em;"},
    )
    # Ollama / OpenAI-compatible endpoints only, off by default so the server's own thinking default applies (#4638)
    local_thinking_off = BooleanField(
        _l('Switch thinking off'),
        default=False,
    )
    extra_headers = LLMExtraHeadersField(
        _l('Extra request headers'),
        validators=[validators.Optional()],
        render_kw={
            "rows": 3,
            "placeholder": "X-Custom-Header: value",
            "autocomplete": "off",
        },
    )
    change_summary_default = TextAreaField(
        _l('Default AI Change Summary prompt'),
        validators=[validators.Optional(), validators.Length(max=2000)],
        render_kw={
            "rows": "12",
            "placeholder": DEFAULT_CHANGE_SUMMARY_PROMPT,
            "style": "width: 100%; ",
        },
        default='',
    )
    max_tokens_per_count_period = IntegerField(
        _l('Max tokens per watch per period'),
        validators=[validators.Optional(), validators.NumberRange(min=0)],
        default=0,
        render_kw={
            "placeholder": "0 = unlimited",
            "style": "width: 8em;",
        },
    )
    token_budget_month = IntegerField(
        _l('Monthly token budget'),
        validators=[validators.Optional(), validators.NumberRange(min=0)],
        default=0,
        render_kw={"style": "width: 10em;"},
    )
    max_input_chars = IntegerField(
        _l('Max input characters'),
        validators=[validators.Optional(), validators.NumberRange(min=1)],
        default=100000,
        render_kw={
            "placeholder": "100000",
            "style": "width: 10em;",
        },
    )
    # Master on/off switch for ALL LLM lookups at runtime. When False, every entry point
    # in evaluator.py (and the restock fallback) short-circuits with a logger.debug
    # message — even if a provider+model is still configured. Saved config and the
    # "configured" badge remain visible so the user can toggle back on without re-entering.
    enabled = BooleanField(
        _l('Enable AI / LLM features'),
        default=True,
    )
    override_diff_with_summary = BooleanField(
        _l('Replace {{diff}} notification token with AI summary'),
        default=True,
    )
    restock_use_fallback_extract = BooleanField(
        _l('Use LLM as a fallback for extracting price and restock info'),
        default=True,
    )
    debug = BooleanField(
        _l('Enable LLM debug logging'),
        default=False,
    )
    thinking_budget = SelectField(
        _l('AI thinking budget (tokens)'),
        choices=[
            ('0',    _l('Off (no thinking)')),
            ('100',  '100'),
            ('500',  '500'),
            ('2000', '2000'),
        ],
        default=str(LLM_DEFAULT_THINKING_BUDGET),
        validators=[validators.Optional()],
    )
    max_summary_tokens = SelectField(
        _l('Max AI summary length (tokens)'),
        choices=[
            ('500',   '500'),
            ('1000',  '1000'),
            ('3000',  '3000'),
            ('5000',  '5000'),
            ('10000', '10000'),
            ('15000', '15000'),
        ],
        default=str(LLM_DEFAULT_MAX_SUMMARY_TOKENS),
        validators=[validators.Optional()],
    )
    budget_action = RadioField(
        _l('When monthly token budget is reached'),
        choices=[
            ('skip_llm',   _l('Skip AI summarisation only (watch still checks)')),
            ('skip_check', _l('Skip the watch check entirely')),
        ],
        default='skip_llm',
    )
    watchlist_overview_summary = RadioField(
        _l('Watchlist "Summary" link compares'),
        choices=[
            ('second_last_version', _l('Previous version (second-last vs latest)')),
            ('since_last_viewed',   _l('Changes since you last viewed the watch')),
        ],
        default='second_last_version',
    )


class globalSettingsForm(Form):
    # Define these as FormFields/"sub forms", this way it matches the JSON storage
    # datastore.data['settings']['application']..
    # datastore.data['settings']['requests']..
    def __init__(self, formdata=None, obj=None, prefix="", data=None, meta=None, **kwargs):
        super().__init__(formdata, obj, prefix, data, meta, **kwargs)

    requests = FormField(globalSettingsRequestForm)
    application = FormField(globalSettingsApplicationForm)
    save_button = SubmitField(_l('Save'), render_kw={"class": "pure-button pure-button-primary"})


class globalLLMSettingsPageForm(Form):
    """The /settings/llm page. Still stored under datastore['settings']['application']['llm'], the
    sub-form keeps the `llm-` field prefix so settings/llm/templates/llm-settings_llm.html renders it unchanged."""
    llm = FormField(globalSettingsLLMForm)
    save_button = SubmitField(_l('Save'), render_kw={"class": "pure-button pure-button-primary"})


def normalise_mcp_public_url(value):
    """The "Public MCP address" as stored (settings.application.mcp_base_url): no trailing slash, and the instance's
    address rather than its MCP endpoint when someone pastes .../mcp/v1."""
    value = (value or '').strip().rstrip('/')
    if value.endswith('/mcp/v1'):
        value = value[:-len('/mcp/v1')].rstrip('/')
    return value


def validate_mcp_public_url(form, field):
    from urllib.parse import urlsplit
    value = normalise_mcp_public_url(field.data)
    if not value:
        return
    parts = urlsplit(value)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.query or parts.fragment or parts.username:
        raise ValidationError(_l('Use a full http:// or https:// address, without ?query or #fragment.'))


class globalMCPSettingsPageForm(Form):
    """The /settings/ai/mcp page ("MCP Server" tab), stored in datastore['settings']['application']['mcp_enabled']. The
    access tokens have their own form, MCPTokenForm."""
    # Also the switch for the OAuth endpoints once they exist (MCP-config.md, point 3)
    enabled = BooleanField(_l('Switch on the MCP and OAuth endpoints'), default=False)
    # Empty for the built-in note (blueprint/mcp INSTRUCTIONS, shown as the placeholder), stored as mcp_note
    note = TextAreaField(_l('MCP Note'), validators=[validators.Optional(), validators.Length(max=4000)])
    # Stored as mcp_anonymous_read: a request with no credentials gets read-only access (blueprint/mcp
    # ANONYMOUS_PERMISSIONS) instead of a 401
    anonymous_read = BooleanField(_l('Allow read-only access without sign-in'), default=False)
    # Empty to build it from each request, stored as mcp_base_url (blueprint/mcp/oauth issuer()). Not the notification
    # Base URL: that one is only for links in notifications
    public_url = StringField(_l('Public MCP address'), validators=[validators.Optional(), validators.Length(max=500),
                                                                   validate_mcp_public_url])
    save_button = SubmitField(_l('Save'), render_kw={"class": "pure-button pure-button-primary"})


class MCPTokenForm(Form):
    """Add or edit one MCP access token (the overlay on the "Access tokens" sub-tab, sent with ajax): its name and its
    None / Read / Write grid, one perm_<area> field per row (see blueprint/mcp/tools.py)."""
    name = StringField(_l('Name'), validators=[validators.DataRequired(), validators.Length(max=64)],
                       render_kw={'placeholder': _l('e.g. Claude Code, laptop'), 'maxlength': 64})
    perm_monitors = RadioField(_l('Monitors'), default='write', choices=[('none', _l('None')), ('read', _l('Read')), ('write', _l('Write'))])
    perm_tags = RadioField(_l('Groups (tags)'), default='write', choices=[('none', _l('None')), ('read', _l('Read')), ('write', _l('Write'))])
    perm_notifications = RadioField(_l('Notifications'), default='read', choices=[('none', _l('None')), ('read', _l('Read')), ('write', _l('Write'))])
    perm_browser = RadioField(_l('Browser steps & JavaScript'), default='none', choices=[('none', _l('None')), ('write', _l('Write'))])
    perm_system = RadioField(_l('System info'), default='read', choices=[('none', _l('None')), ('read', _l('Read'))])
    # The groups (tags) the token is limited to, none ticked for every monitor. Choices are the tags, set by the routes
    tags = SelectMultipleField(_l('Only these groups'), choices=[], validate_choice=True,
                               widget=widgets.ListWidget(prefix_label=False), option_widget=widgets.CheckboxInput())


class extractDataForm(Form):
    extract_regex = StringField(_l('RegEx to extract'), validators=[validators.DataRequired(), ValidateSinglePythonRegexString()])
    extract_submit_button = SubmitField(_l('Extract as CSV'), render_kw={"class": "pure-button pure-button-primary"})

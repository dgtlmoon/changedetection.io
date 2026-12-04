"""First-run setup: a few small pages a brand-new install goes through before anything else.

    welcome -> password -> theme -> timezone -> notifications -> done

(theme only when a skin is installed to choose from, see changedetectionio/skins)

Only a datastore that was created by this version or later starts it (store.init_fresh_install() sets
settings.application.welcome_wizard_pending); an install that has no such key was set up long ago and never
sees it. Until it is finished every page of the app leads here (flask_app.py, welcome_wizard_first).

Every step is a plain form post, the script on the page only adds comforts (generate/copy a password,
the browser's own timezone, a ticking clock).

  SALTED_PASS            the password comes from the environment: no password step
  DISABLE_WELCOME_WIZARD   no setup pages at all (unattended installs, installs behind their own login)
"""
import os
import secrets

from flask import Blueprint, redirect, render_template, request, session, url_for
from flask_babel import gettext

from changedetectionio.strtobool import strtobool

PENDING_KEY = 'welcome_wizard_pending'
PASSWORD_MIN_LENGTH = 8
# The same rule for the browser to check before the form is sent (the pattern attribute, which has \p{..})
PASSWORD_HTML_PATTERN = r'(?=.*\p{L})(?=.*[^\p{L}\s]).{%d,}' % PASSWORD_MIN_LENGTH
# No look-alikes (0/O, 1/l/I), so one read off a screen and typed elsewhere is typed right
GENERATED_ALPHABET = 'abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789'
GENERATED_LENGTH = 20


def is_pending(datastore):
    """True while this install still has its first-run setup to go through."""
    if not datastore.data['settings']['application'].get(PENDING_KEY):
        return False
    return not strtobool(os.getenv('DISABLE_WELCOME_WIZARD', 'false'))


def password_from_environment():
    return bool(os.getenv('SALTED_PASS'))


def password_problem(password):
    """Why this password is not accepted, or None when it is: long enough, with a letter and with a number
    or symbol."""
    password = password or ''
    if len(password) < PASSWORD_MIN_LENGTH:
        return gettext('Use at least %(count)s characters.', count=PASSWORD_MIN_LENGTH)
    if not any(c.isalpha() for c in password) or not any(not c.isalpha() and not c.isspace() for c in password):
        return gettext('Use letters together with at least one number or symbol.')
    return None


def generate_password():
    """Random, and always within password_problem()'s rule."""
    while True:
        password = ''.join(secrets.choice(GENERATED_ALPHABET) for _ in range(GENERATED_LENGTH))
        if any(c.isalpha() for c in password) and any(c.isdigit() for c in password):
            return password


def construct_blueprint(datastore):
    welcome_wizard_blueprint = Blueprint('welcome_wizard', __name__, template_folder='templates', static_folder='static')

    def steps():
        # The password step is left out only when the environment holds the password. One that was set a
        # moment ago in this very setup keeps its place, so the row of dots does not change under the reader.
        names = ['welcome']
        if not password_from_environment():
            names.append('password')
        # Something to choose between: the default look alone is not a choice
        if theme_choices(with_pictures=False):
            names.append('theme')
        return names + ['timezone', 'notifications', 'done']

    def theme_choices(with_pictures=True):
        """The installed skins as [{'id', 'name', 'description', 'screenshot', 'css', 'stylesheet'}], the default look first ('' is its
        id, as in Settings). Empty when no skin is installed. description is the skin's own few words (short_description), screenshot
        the address of its picture; either can be None."""
        from changedetectionio import skins
        installed = skins.available_skins()
        if not installed:
            return []
        choices = []
        for skin_id, name in [(skins.DEFAULT_SKIN_ID, gettext('Default'))] + installed:
            picture = description = None
            if with_pictures:
                picture = skins.skin_screenshot(skin_id)
                try:
                    description = skins.load_skin(skin_id).get('short_description')
                except skins.SkinError:
                    pass
                # The default look's own words are ours, so they can be translated (the same as in its file)
                if skin_id == skins.DEFAULT_SKIN_ID and description == 'Fresh and modern':
                    description = gettext('Fresh and modern')
            # What the page loads to wear this skin, so picking one can dress the page there and then
            css = stylesheet = None
            if with_pictures and skin_id != skins.DEFAULT_SKIN_ID:
                etag = skins.skin_etag(skin_id)
                if etag:
                    css = url_for('skin_css', skin_id=skin_id, v=etag)
                try:
                    own = skins.load_skin(skin_id).get('stylesheet')
                except skins.SkinError:
                    own = None
                own_etag = skins.skin_asset_etag(skin_id, own) if own else None
                if own_etag:
                    stylesheet = url_for('skin_asset', skin_id=skin_id, filename=own, v=own_etag)
            choices.append({
                'id': '' if skin_id == skins.DEFAULT_SKIN_ID else skin_id,
                'name': name,
                'description': description,
                'css': css,
                'stylesheet': stylesheet,
                'screenshot': url_for('skin_asset', skin_id=skin_id, filename=picture['file'], v=picture['etag']) if picture else None,
            })
        return choices

    def password_is_set():
        return bool(datastore.data['settings']['application'].get('password')) or password_from_environment()

    def url_of(step):
        return url_for('welcome_wizard.step', step=step)

    def render(step, **kwargs):
        names = steps()
        position = names.index(step)
        return render_template('welcome-wizard.html',
                               step=step,
                               steps=names,
                               position=position,
                               back_url=url_of(names[position - 1]) if position else None,
                               **kwargs)

    @welcome_wizard_blueprint.route('/', methods=['GET'])
    def index():
        if not is_pending(datastore):
            return redirect(url_for('watchlist.index'))
        return redirect(url_of('welcome'))

    @welcome_wizard_blueprint.route('/<string:step>', methods=['GET', 'POST'])
    def step(step):
        if not is_pending(datastore):
            return redirect(url_for('watchlist.index'))

        names = steps()
        if step not in names:
            return redirect(url_of('welcome'))
        following = names[names.index(step) + 1] if step != names[-1] else None

        # Nothing after the password step before there is a password
        if 'password' in names and names.index(step) > names.index('password') and not password_is_set():
            return redirect(url_of('password'))

        # Pages that only say something: on to the next
        if step in ('welcome', 'notifications'):
            if request.method == 'POST':
                return redirect(url_of(following))
            return render(step)

        if step == 'password':
            if password_is_set():
                # Set already (a moment ago, here): it is changed in Settings from now on, not by whoever
                # opens this address again
                if request.method == 'POST':
                    return redirect(url_of(following))
                return render(step, password_done=True)

            error = None
            if request.method == 'POST':
                password = request.form.get('password', '')
                error = password_problem(password)
                if not error:
                    from changedetectionio.forms import SaltyPasswordField
                    datastore.data['settings']['application']['password'] = SaltyPasswordField.build_password(None, password)
                    datastore.commit()

                    # Whoever set it carries on logged in, the rest of the setup is behind the password now
                    import flask_login
                    from changedetectionio.flask_app import User
                    user = User()
                    user.id = "defaultuser@changedetection.io"
                    flask_login.login_user(user, remember=True)
                    return redirect(url_of(following))

            # ?generate=1: a suggestion made here, for a browser without the script that makes one in the page
            suggested = generate_password() if request.args.get('generate') else ''
            return render(step,
                          error=error,
                          suggested_password=suggested,
                          generated_alphabet=GENERATED_ALPHABET,
                          generated_length=GENERATED_LENGTH,
                          password_min_length=PASSWORD_MIN_LENGTH,
                          password_pattern=PASSWORD_HTML_PATTERN)

        if step == 'theme':
            choices = theme_choices()
            ui = datastore.data['settings']['application'].setdefault('ui', {})
            if request.method == 'POST':
                chosen = request.form.get('skin', '')
                # Only ever one of those offered
                if chosen in [c['id'] for c in choices]:
                    ui['skin'] = chosen
                    datastore.commit()
                    # A skin this browser was only looking at (?skin=) is not kept over the one just chosen
                    session.pop('skin', None)
                return redirect(url_of(following))
            return render(step, theme_choices=choices, selected_skin=ui.get('skin') or '')

        if step == 'timezone':
            from zoneinfo import available_timezones
            known = available_timezones()
            application = datastore.data['settings']['application']
            saved = application.get('scheduler_timezone_default')
            error = None
            chosen = saved or os.getenv('TZ') or 'UTC'

            if request.method == 'POST':
                chosen = (request.form.get('timezone') or '').strip()
                if not chosen or chosen in known:
                    if chosen:
                        application['scheduler_timezone_default'] = chosen
                        datastore.commit()
                    return redirect(url_of(following))
                error = gettext('Not a timezone name, choose one from the list.')

            from datetime import datetime
            from zoneinfo import ZoneInfo
            try:
                time_there = datetime.now(ZoneInfo(chosen)).strftime('%H:%M')
            except Exception:
                time_there = ''
            return render(step,
                          error=error,
                          timezone=chosen,
                          timezone_is_saved=bool(saved),
                          time_there=time_there,
                          available_timezones=sorted(known))

        # 'done'
        if request.method == 'POST':
            datastore.data['settings']['application'].pop(PENDING_KEY, None)
            datastore.commit()
            from changedetectionio.blueprint.add_watch_ui import browser_config
            if browser_config.has_visual_browser(datastore):
                return redirect(url_for('add_watch_ui.add_watch_ui_index'))
            return redirect(url_for('watchlist.index'))
        return render(step)

    return welcome_wizard_blueprint

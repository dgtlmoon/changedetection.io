"""The browsers that are logged in, for "Log out all sessions" on the settings page.

A login is a signed cookie and nothing else, the server keeps no list of them. This is that list, and only a
list: what decides whether a cookie is a login is still its fingerprint (flask_app.password_fingerprint()).

    <datastore>/login-sessions.json
        {"fingerprint": "...", "sessions": {"<id>": {"device", "mobile", "since", "last_seen"}}}

    id          random, kept in the browser's session cookie ('login_sid'). A browser that is logged in and has
                none (logged in before this existed, or came back with only its "remember me" cookie) gets one
                at its next page, so it is in the list too.
    device      "Firefox · Linux", as much as describe_user_agent() can tell. Neither the user agent itself nor
                the address of the browser is kept: the list is to recognise one's own browsers by, no more.
    fingerprint of the logins the list is of. When it is not the current one (the password was changed or
                removed, or everything was logged out) the list is of logins that no longer work: it is empty.

Written when a browser is new and at most once an hour for one that is still around, never for every request.
"""
import json
import os
import re
import secrets
import threading
import time

from loguru import logger

FILENAME = 'login-sessions.json'
SESSION_KEY = 'login_sid'
# The most that are kept, the ones idle the longest go first
MAX_SESSIONS = 50
# A browser that is still around is written down again after this long
LAST_SEEN_WRITE_SECONDS = 3600

_lock = threading.Lock()
# {datastore_path: {'fingerprint': str, 'sessions': {id: {...}}}}
_loaded = {}


def _path(datastore_path):
    return os.path.join(datastore_path, FILENAME)


def _state(datastore_path, fingerprint):
    """What is kept for this datastore, read once. Emptied when it is of another fingerprint. Call with _lock."""
    state = _loaded.get(datastore_path)
    if state is None:
        state = {'fingerprint': fingerprint, 'sessions': {}}
        try:
            with open(_path(datastore_path), 'r', encoding='utf-8') as f:
                stored = json.load(f)
            if isinstance(stored.get('sessions'), dict):
                state = {'fingerprint': stored.get('fingerprint'), 'sessions': stored['sessions']}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as e:
            logger.warning(f"Could not read {FILENAME}, starting the list of logged in browsers again: {e}")
        _loaded[datastore_path] = state
    if state['fingerprint'] != fingerprint:
        state['fingerprint'] = fingerprint
        state['sessions'] = {}
    return state


def _write(datastore_path, state):
    path = _path(datastore_path)
    try:
        with open(path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(state, f)
        os.replace(path + '.tmp', path)
    except OSError as e:
        logger.warning(f"Could not write {FILENAME}: {e}")


def new_id():
    return secrets.token_hex(8)


def seen(datastore_path, fingerprint, session_id, user_agent):
    """The logged in browser `session_id` made a request."""
    now = int(time.time())
    with _lock:
        state = _state(datastore_path, fingerprint)
        sessions = state['sessions']
        entry = sessions.get(session_id)
        if entry and now - entry.get('last_seen', 0) < LAST_SEEN_WRITE_SECONDS:
            return
        if entry is None:
            entry = sessions[session_id] = {'since': now}
        device, mobile = describe_user_agent(user_agent)
        entry.update({'device': device, 'mobile': mobile, 'last_seen': now})
        for idle in sorted(sessions, key=lambda k: sessions[k].get('last_seen', 0))[:max(0, len(sessions) - MAX_SESSIONS)]:
            del sessions[idle]
        _write(datastore_path, state)


def forget(datastore_path, fingerprint, session_id):
    """That browser logged out."""
    with _lock:
        state = _state(datastore_path, fingerprint)
        if state['sessions'].pop(session_id, None) is not None:
            _write(datastore_path, state)


def clear(datastore_path, fingerprint):
    """Everything was logged out: the list starts again, for the logins of `fingerprint`."""
    with _lock:
        state = _state(datastore_path, fingerprint)
        state['sessions'] = {}
        _write(datastore_path, state)


def listed(datastore_path, fingerprint, current_id=None):
    """The logged in browsers, the one asking first and then the most recently seen:
    [{'id', 'device', 'mobile', 'since', 'last_seen', 'current'}]"""
    with _lock:
        sessions = {k: dict(v) for k, v in _state(datastore_path, fingerprint)['sessions'].items()}
    rows = [dict(entry, id=session_id, current=session_id == current_id) for session_id, entry in sessions.items()]
    return sorted(rows, key=lambda row: (not row['current'], -row.get('last_seen', 0)))


# First match wins: the ones that also name another browser in their user agent come before it
_BROWSERS = (
    ('Edge', r'Edg(?:e|A|iOS)?/'),
    ('Opera', r'OPR/|Opera'),
    ('Vivaldi', r'Vivaldi/'),
    ('Samsung Internet', r'SamsungBrowser/'),
    ('Firefox', r'Firefox/|FxiOS/'),
    ('Chrome', r'Chrome/|CriOS/|Chromium/'),
    ('Safari', r'Safari/'),
    ('curl', r'^curl/'),
)
_SYSTEMS = (
    ('Android', r'Android', True),
    ('iPhone', r'iPhone|iPod', True),
    ('iPad', r'iPad', True),
    ('Windows', r'Windows', False),
    ('ChromeOS', r'CrOS', False),
    ('macOS', r'Macintosh|Mac OS X', False),
    ('Linux', r'Linux|X11', False),
)


def describe_user_agent(user_agent):
    """("Firefox on Linux", is it a phone or tablet) from a browser's user agent, as much of it as can be told.
    ("", False) when nothing can."""
    user_agent = user_agent or ''
    browser = next((name for name, pattern in _BROWSERS if re.search(pattern, user_agent)), None)
    system, mobile = next(((name, mobile) for name, pattern, mobile in _SYSTEMS if re.search(pattern, user_agent)), (None, False))
    if browser and system:
        return f"{browser} · {system}", mobile
    return browser or system or '', mobile

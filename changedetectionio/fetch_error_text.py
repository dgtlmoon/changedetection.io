"""The fixed wordings of a failed fetch.

A watch's last_error is always stored in English: the worker that writes it has no user and so no language, and the
stored text is what the API, the CSV export, the search of the watch list and plugins (watch_list_error_actions)
read. It is translated where it is shown to somebody, with translated().
"""


def _l(text):
    """Only marks the text for `python setup.py extract_messages`. Not flask_babel's lazy_gettext: what is stored
    has to be the English text itself."""
    return text


# What the site answered -> what the watch says
HTTP_STATUS_ERRORS = {
    403: _l("Error - 403 (Access denied) received"),
    404: _l("Error - 404 (Page not found) received"),
    407: _l("Error - 407 (Proxy authentication required) received, did you need a username and password for the proxy?"),
    410: _l("Error - 410 (Page is gone) received"),
    500: _l("Error - 500 (Internal server error) received from the web site"),
}

_FIXED = frozenset(HTTP_STATUS_ERRORS.values())


def translated(stored_error):
    """The stored English error in the language of whoever is looking, when it is one of the fixed wordings.
    Anything else (a message with a site's own text in it, a plugin's error) is returned as it is."""
    if stored_error in _FIXED:
        from flask_babel import gettext
        return gettext(stored_error)
    return stored_error

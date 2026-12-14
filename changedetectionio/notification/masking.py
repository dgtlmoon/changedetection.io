"""Notification URLs carry their own credentials (mailto://user:password@..., webhook tokens), these
are the forms of them that are fit for a log line, the notification log or an assistant."""


def _mask_sent_along_values(masked):
    """Apprise's privacy form of a URL keeps what the URL sends along as it is: a header (?+Authorization=...), a
    field of the payload (?:token=...) or a parameter of the request (?-key=...). An API key more often than not,
    so the name stays and what it is set to does not (GHSA-2ghj-x7jq-hjr2)."""
    from urllib.parse import unquote
    base, question, query = masked.partition('?')
    if not query:
        return masked
    query, hash_sign, fragment = query.partition('#')
    pairs = []
    for pair in query.split('&'):
        # (not parse_qsl: the + of ?+X-Api-Key= is what says that it is a header)
        key, equals, value = pair.partition('=')
        if value and unquote(key)[:1] in ('+', '-', ':'):
            pair = f"{key}{equals}{MASKED}"
        pairs.append(pair)
    return f"{base}{question}{'&'.join(pairs)}{hash_sign}{fragment}"


def mask_notification_url(url):
    """An Apprise URL with its secrets hidden"""
    try:
        import apprise
        # Registers changedetection.io's own get:// post:// ... handlers so their URLs can be read too
        import changedetectionio.notification.apprise_plugin.custom_handlers  # noqa: F401
        instance = apprise.Apprise.instantiate(url)
        if instance:
            masked = _mask_sent_along_values(instance.url(privacy=True))
            if masked.rstrip('/').endswith(':'):
                # changedetection.io's own get:// post:// ... handlers give back the scheme alone. Say
                # where it goes at least, the path and query can be the secret (a webhook) so not those.
                from urllib.parse import urlsplit
                host = urlsplit(url).hostname
                if host:
                    return f"{masked.rstrip('/')}//{host}/****"
            return masked
    except Exception:
        pass
    scheme = url.split('://', 1)[0] if '://' in url else ''
    return f"{scheme}://****" if scheme else '****'


def notification_url_for_logs(url):
    """Where a notification goes, for a log line: its scheme and host and nothing else.

    Unlike mask_notification_url() this does not ask Apprise about the URL. process_notification()
    collects everything Apprise logs while it works and treats a warning in there as a failed send,
    and reading a URL Apprise has no service for (null://) logs one.
    """
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url)
        if parts.scheme and parts.hostname:
            return f"{parts.scheme}://{parts.hostname}/****"
        if parts.scheme:
            return f"{parts.scheme}://****"
    except Exception:
        pass
    return '****'


# Apprise's own options of a notification URL, what they are set to is never a secret
_PLAIN_OPTIONS = frozenset(('format', 'overflow', 'retry', 'wait', 'optional', 'cto', 'rto', 'verify', 'method', 'emojis', 'tz'))
_URL_PARTS = None
MASKED = '****'


def _url_words(url):
    """Every part of a URL between its separators, as written and decoded"""
    global _URL_PARTS
    import re
    from urllib.parse import unquote_plus
    if _URL_PARTS is None:
        _URL_PARTS = re.compile(r'[/?&=:@#,\s]+')
    words = set()
    for form in (url, unquote_plus(url)):
        for word in _URL_PARTS.split(form):
            words.add(word)
            words.add(unquote_plus(word))
    words.discard('')
    return words


def notification_url_secrets(url):
    """The parts of a notification URL that are not to be shown: everything of it that its masked form
    (mask_notification_url(), what Apprise marks as private) leaves out, and the value of any header it sets."""
    from urllib.parse import urlsplit, unquote
    url = (url or '').strip()
    if not url:
        return set()
    shown = _url_words(mask_notification_url(url))
    query = urlsplit(url).query if '://' in url else ''
    plain = set()
    secrets = set()
    for pair in query.split('&'):
        # (not parse_qsl: the + of ?+X-Api-Key= is what says that it is a header)
        key, _, value = pair.partition('=')
        key = unquote(key)
        if not key or not value:
            continue
        if key.lower() in _PLAIN_OPTIONS:
            plain |= _url_words(value)
        elif key[:1] in '+-:':
            # A header or a field that is sent along, an API key more often than not
            secrets |= _url_words(value)
        # (the name of an option says nothing)
        plain |= _url_words(key) | {key, key.lstrip('+-:')}
    secrets |= _url_words(url) - shown - plain
    scheme = url.split('://', 1)[0] if '://' in url else ''
    # Too short to tell from ordinary text, and would take the log apart
    return {s for s in secrets if len(s) >= 3 and s != scheme and s != MASKED}


def strip_notification_secrets(text, urls):
    """A text (what the sender logged, an error) without the secrets of these notification URLs. The sender
    hides them where it names the URL, not where it logs the address it really posts to or what came back."""
    from urllib.parse import quote
    if not text:
        return text
    secrets = set()
    for url in urls or []:
        try:
            secrets |= notification_url_secrets(url)
        except Exception:
            # Never the unmasked text because a URL could not be read
            return MASKED
    for secret in sorted(secrets, key=len, reverse=True):
        for form in {secret, quote(secret, safe='')}:
            text = text.replace(form, MASKED)
    return text


def trim_sender_log(text, limit, keep_last_problem=False):
    """At most `limit` characters of a sender's log, saying so when some of it was left out. With
    keep_last_problem its last warning or error line is kept after that: it is what the failure is told by."""
    text = str(text or '')
    if len(text) <= limit:
        return text
    trimmed = text[:limit].rstrip() + f"\n... (trimmed at {limit} chars)"
    if keep_last_problem:
        problems = [line for line in text[limit:].splitlines()
                    if ' - WARNING - ' in line or ' - ERROR - ' in line or ' - CRITICAL - ' in line]
        if problems:
            trimmed += "\n" + problems[-1][:limit]
    return trimmed

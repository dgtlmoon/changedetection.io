"""Very basic flood protection for the login form: after a few wrong passwords in a row, the same address has
to wait before it may try again.

A pause inside the request would do the same, but the app serves one request at a time, so it would hold up
everybody. This refuses the attempt straight away, before the password is looked at.

What it keeps is in memory only (gone on restart, fine for a wait of seconds): for each address the number
of wrong passwords in a row and when the last one was.

Decisions, each from a known way such protection goes wrong:

- A few tries are free (FREE_ATTEMPTS). A typo is not an attack, and several people can share one address
  (an office, a mobile network).
- An IPv6 address counts as its /64. One subscriber is given at least that many addresses, counting each on
  its own would be no limit at all.
- Behind a reverse proxy that is not announced (USE_X_SETTINGS unset) every visitor has the proxy's address.
  Counting on that address would let anybody keep everybody out, the owner included, so such requests are
  not counted at all and a warning says once how to get it working.
- Trying during the wait is refused and not counted: it does not make the wait longer.
- Only the address the app itself trusts is used (request.remote_addr, after the trusted-proxy handling of
  forwarded_headers.py), never a header read here.
- Time is the monotonic clock, a change of the system clock neither lets anyone in early nor keeps them out.
- The memory used is bounded (MAX_REMEMBERED).

Not used when the request guard is on (guard.py), which has its own rate limits.

  LOGIN_FLOOD_PROTECTION   on/off, default on
"""
import ipaddress
import os
import time

from loguru import logger

from changedetectionio.strtobool import strtobool

WAIT_SECONDS = 10
# Wrong passwords in a row that cost nothing; the one after them, and every one after that, costs the wait
FREE_ATTEMPTS = 3
# A run of wrong passwords is forgotten when nothing more came from the address for this long
FORGET_AFTER_SECONDS = 15 * 60
# Addresses remembered at once. When there are this many, those idle the longest are dropped.
MAX_REMEMBERED = 5000

# key -> [wrong passwords in a row, time of the last one]
_failures = {}
_warned_about_proxy = False


def active():
    try:
        if not strtobool(os.getenv('LOGIN_FLOOD_PROTECTION', 'on')):
            return False
    except ValueError:
        pass
    from changedetectionio.guard import guard_enabled
    return not guard_enabled()


def client_key(request):
    """What the wrong passwords of this request are counted under, or None when they are not counted."""
    global _warned_about_proxy

    if not active():
        return None
    try:
        address = ipaddress.ip_address((request.remote_addr or '').split('%')[0])
    except ValueError:
        return None
    if getattr(address, 'ipv4_mapped', None):
        address = address.ipv4_mapped

    # A proxy's own address, with a header that says somebody else is behind it, and nothing in the app took
    # that header in (ProxyFix leaves a note when it does): the real visitors cannot be told apart.
    if (address.is_loopback or address.is_private) \
            and request.headers.get('X-Forwarded-For') \
            and 'werkzeug.proxy_fix.orig' not in request.environ:
        if not _warned_about_proxy:
            _warned_about_proxy = True
            logger.warning(
                "Login flood protection is not applied: requests arrive through a reverse proxy, so every visitor "
                "has the proxy's address. Set USE_X_SETTINGS=1 (and the trusted proxies) so the visitor's own "
                "address is known."
            )
        return None

    if address.version == 6:
        return str(ipaddress.ip_network((address, 64), strict=False).network_address) + '/64'
    return str(address)


def seconds_left(key, now=None):
    """How long whoever is counted under this key still has to wait, 0 when they may try."""
    if not key:
        return 0
    entry = _failures.get(key)
    if not entry:
        return 0
    now = time.monotonic() if now is None else now
    count, failed_at = entry
    since = now - failed_at
    if since >= FORGET_AFTER_SECONDS:
        _failures.pop(key, None)
        return 0
    if count < FREE_ATTEMPTS:
        return 0
    left = WAIT_SECONDS - since
    if left <= 0:
        return 0
    return int(left) + (0 if left == int(left) else 1)


def record_failure(key, now=None):
    if not key:
        return
    now = time.monotonic() if now is None else now
    entry = _failures.get(key)
    if entry and now - entry[1] < FORGET_AFTER_SECONDS:
        entry[0] += 1
        entry[1] = now
        return

    if len(_failures) >= MAX_REMEMBERED:
        for other in [k for k, (_c, t) in _failures.items() if now - t >= FORGET_AFTER_SECONDS]:
            del _failures[other]
        if len(_failures) >= MAX_REMEMBERED:
            # Still full of recent ones: the longest idle tenth goes
            for other in sorted(_failures, key=lambda k: _failures[k][1])[:max(1, MAX_REMEMBERED // 10)]:
                del _failures[other]
    _failures[key] = [1, now]


def forget(key=None):
    """The right password clears its address; with no key, everything (tests)."""
    global _warned_about_proxy
    if key is None:
        _failures.clear()
        _warned_about_proxy = False
    else:
        _failures.pop(key, None)

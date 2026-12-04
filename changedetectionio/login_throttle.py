"""Very basic flood protection for the login form: after a wrong password, the same address waits before it
may try again.

A pause inside the request would do the same, but the app serves one request at a time, so it would hold up
everybody. This refuses the attempt straight away and keeps only the time of each address's last wrong
password, in memory (gone on restart, which is fine for a wait of seconds).

Not used when the request guard is on (guard.py), which has its own rate limits.

  LOGIN_RETRY_WAIT_SECONDS   seconds to wait after a wrong password, default 10, 0 switches it off
"""
import os
import time

DEFAULT_WAIT_SECONDS = 10
# Addresses remembered at once. Each is forgotten when its wait is over, so this many means that many
# different addresses failed within one wait: all are forgotten then, the memory used never grows past this.
MAX_REMEMBERED = 5000

_last_failure = {}


def wait_seconds():
    try:
        return max(0, int(os.getenv('LOGIN_RETRY_WAIT_SECONDS', DEFAULT_WAIT_SECONDS)))
    except ValueError:
        return DEFAULT_WAIT_SECONDS


def active():
    if not wait_seconds():
        return False
    from changedetectionio.guard import guard_enabled
    return not guard_enabled()


def seconds_left(address, now=None):
    """How long this address still has to wait, 0 when it may try."""
    if not active() or not address:
        return 0
    failed_at = _last_failure.get(address)
    if failed_at is None:
        return 0
    now = time.monotonic() if now is None else now
    left = wait_seconds() - (now - failed_at)
    if left <= 0:
        _last_failure.pop(address, None)
        return 0
    return int(left) + (0 if left == int(left) else 1)


def record_failure(address, now=None):
    if not active() or not address:
        return
    now = time.monotonic() if now is None else now
    wait = wait_seconds()
    for other in [a for a, t in _last_failure.items() if now - t >= wait]:
        del _last_failure[other]
    if len(_last_failure) >= MAX_REMEMBERED:
        _last_failure.clear()
    _last_failure[address] = now


def forget(address=None):
    """A right password clears the address; with no address, everything (tests)."""
    if address is None:
        _last_failure.clear()
    else:
        _last_failure.pop(address, None)

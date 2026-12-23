"""Going through every watch in one go (the watch list, the API's list of watches).

What a watch uses is worked out from the settings each time it is asked for, so nothing kept can be out of date:
which groups are switched on to decide a setting, which proxies there are (proxies.json is read from disk). For one
watch that is nothing, for 100,000 of them in one request it is the same answer made 100,000 times.

Inside `with one_listing():` such an answer is made once and used for the rest of the block. It is gone when the
block ends, the next request works it out again.
"""
from contextlib import contextmanager
from contextvars import ContextVar

_answers = ContextVar('listing_scope_answers', default=None)


@contextmanager
def one_listing():
    if _answers.get() is not None:
        # Already in one (a listing that calls another)
        yield
        return
    token = _answers.set({})
    try:
        yield
    finally:
        _answers.reset(token)


def once_per_listing(key, make):
    """make() for this key: once for the listing that is going on, or simply now when there is none"""
    answers = _answers.get()
    if answers is None:
        return make()
    if key not in answers:
        answers[key] = make()
    return answers[key]

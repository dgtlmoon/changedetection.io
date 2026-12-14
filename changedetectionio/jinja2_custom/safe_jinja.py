"""
Safe Jinja2 render with max payload sizes

See https://jinja.palletsprojects.com/en/3.1.x/sandbox/#security-considerations
"""

import jinja2.sandbox
import typing as t
import os
import time
from .extensions.TimeExtension import TimeExtension
from .plugins import regex_replace, unixtime

JINJA2_MAX_RETURN_PAYLOAD_SIZE = 1024 * int(os.getenv("JINJA2_MAX_RETURN_PAYLOAD_SIZE_KB", 1024 * 10))

# The sandbox keeps a template away from the application, it does not keep it from being a lot of work: nested
# loops, "a" * 10000000000, 9 ** 9 ** 9. Whoever writes the templates is the installation's own user (anybody when
# no password is set), so these are limits against the obvious, not a jail (GHSA-rf2h-w485-whw7, GHSA-8x7r-2g5q-7q7h)
JINJA2_MAX_RENDER_SECONDS = int(os.getenv("JINJA2_MAX_RENDER_SECONDS", 30))
# All the range() of one render together, the sandbox's own limit is 100000 for each range() on its own
JINJA2_MAX_RANGE_ITERATIONS = 1_000_000
# 9 ** 9 ** 9 is one operation that never comes back, a number of this many bits is far past any real use
_MAX_POWER_RESULT_BITS = 100_000


class _RenderBudget:
    """What one render has used up, checked from the places a template can be made to loop or grow in"""

    def __init__(self):
        self.deadline = time.monotonic() + JINJA2_MAX_RENDER_SECONDS
        self.range_iterations = 0

    def check_time(self):
        if time.monotonic() > self.deadline:
            raise jinja2.sandbox.SecurityError(f"Template took longer than {JINJA2_MAX_RENDER_SECONDS} seconds to render")

    def counted_range(self, *args):
        """range() for a template: every item handed out counts, also when the same range is gone through again"""
        numbers = jinja2.sandbox.safe_range(*args)
        budget = self

        class CountedRange:
            def __len__(self):
                return len(numbers)

            def __getitem__(self, item):
                return numbers[item]

            def __iter__(self):
                for number in numbers:
                    budget.range_iterations += 1
                    if budget.range_iterations > JINJA2_MAX_RANGE_ITERATIONS:
                        raise jinja2.sandbox.SecurityError(
                            f"Template went through more than {JINJA2_MAX_RANGE_ITERATIONS} items of range()")
                    if not budget.range_iterations % 1000:
                        budget.check_time()
                    yield number

        return CountedRange()


class LimitedSandboxedEnvironment(jinja2.sandbox.ImmutableSandboxedEnvironment):
    """The sandbox, with a limit on how much work and how much output one render may be"""

    # Looked at before they are done (and so not worked out when the template is compiled either)
    intercepted_binops = frozenset(['*', '**'])

    def call_binop(self, context, operator, left, right):
        if operator == '*':
            for repeated, times in ((left, right), (right, left)):
                if isinstance(repeated, (str, bytes, list, tuple)) and isinstance(times, int) \
                        and len(repeated) * times > JINJA2_MAX_RETURN_PAYLOAD_SIZE:
                    raise jinja2.sandbox.SecurityError("Template repeats a text or list more often than its output may be long")
        elif operator == '**':
            if isinstance(left, int) and isinstance(right, int) and right > 0 \
                    and max(left.bit_length(), 1) * right > _MAX_POWER_RESULT_BITS:
                raise jinja2.sandbox.SecurityError("Template raises a number to too large a power")
        return super().call_binop(context, operator, left, right)

    def render_limited(self, template_str, args=None) -> str:
        """Render, stopping where the output has reached JINJA2_MAX_RETURN_PAYLOAD_SIZE (what is there is returned,
        as it always was cut off there) and refusing to go on after JINJA2_MAX_RENDER_SECONDS."""
        budget = _RenderBudget()
        template = self.from_string(template_str, globals={'range': budget.counted_range})
        pieces, size = [], 0
        # Piece by piece: render() makes all of it first, however much that is
        for piece in template.generate(args or {}):
            pieces.append(piece)
            size += len(piece)
            if size >= JINJA2_MAX_RETURN_PAYLOAD_SIZE:
                break
            budget.check_time()
        return ''.join(pieces)[:JINJA2_MAX_RETURN_PAYLOAD_SIZE]


# Default extensions - can be overridden in create_jinja_env()
DEFAULT_JINJA2_EXTENSIONS = [TimeExtension]

def create_jinja_env(extensions=None, **kwargs) -> LimitedSandboxedEnvironment:
    """
    Create a sandboxed Jinja2 environment with our custom extensions and default timezone.

    Args:
        extensions: List of extension classes to use (defaults to DEFAULT_JINJA2_EXTENSIONS)
        **kwargs: Additional arguments to pass to ImmutableSandboxedEnvironment

    Returns:
        Configured Jinja2 environment
    """
    if extensions is None:
        extensions = DEFAULT_JINJA2_EXTENSIONS

    jinja2_env = LimitedSandboxedEnvironment(
        extensions=extensions,
        **kwargs
    )

    # Get default timezone from environment variable
    default_timezone = os.getenv('TZ', 'UTC').strip()
    jinja2_env.default_timezone = default_timezone

    # Register custom filters
    jinja2_env.filters['regex_replace'] = regex_replace
    jinja2_env.filters['unixtime'] = unixtime

    return jinja2_env


# This is used for notifications etc, so actually it's OK to send custom HTML such as <a href> etc, but it should limit what data is available.
# (Which also limits available functions that could be called)
def render(template_str, **args: t.Any) -> str:
    return create_jinja_env().render_limited(template_str, args)

def render_fully_escaped(content):
    """
    Escape HTML content safely.

    MEMORY LEAK FIX: Use markupsafe.escape() directly instead of creating
    Jinja2 environments (was causing 1M+ compilations per page load).
    Simpler, faster, and no concerns about environment state.
    """
    from markupsafe import escape
    return str(escape(content))

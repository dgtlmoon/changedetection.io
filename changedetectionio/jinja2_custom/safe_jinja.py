"""
Safe Jinja2 render with max payload sizes

See https://jinja.palletsprojects.com/en/3.1.x/sandbox/#security-considerations
"""

import jinja2.sandbox
import typing as t
import os
from . import limits
from .extensions.TimeExtension import TimeExtension
from .plugins import regex_replace, unixtime


class LimitedSandboxedEnvironment(limits.LimitsMixin, jinja2.sandbox.ImmutableSandboxedEnvironment):
    """The sandbox, with a limit on how much work and how much output one render may be (see limits.py)"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, finalize=self.finalize_output, **kwargs)

    def render_limited(self, template_str, args=None) -> str:
        """Render, stopping where the output has reached JINJA2_MAX_RETURN_PAYLOAD_SIZE (what is there is returned,
        as it always was cut off there) and refusing to go on after JINJA2_MAX_RENDER_SECONDS."""
        self.budget = budget = limits.RenderBudget()
        template = self.from_string(template_str, globals={'range': budget.counted_range})
        pieces, size = [], 0
        # Piece by piece: render() makes all of it first, however much that is
        for piece in template.generate(args or {}):
            pieces.append(piece)
            size += len(piece)
            if size >= limits.JINJA2_MAX_RETURN_PAYLOAD_SIZE:
                break
            budget.check_time()
        return ''.join(pieces)[:limits.JINJA2_MAX_RETURN_PAYLOAD_SIZE]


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

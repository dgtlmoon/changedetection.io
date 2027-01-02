"""
Safe Jinja2 render with max payload sizes

A template that can't be a lot of work (tokens, {% if %}, {% now %}, a few filters) is rendered right here, any other
one in a process of its own that has a limit on its memory and time, see isolated_render.py

See https://jinja.palletsprojects.com/en/3.1.x/sandbox/#security-considerations
"""

import jinja2.sandbox
import os
import re
import time
import typing as t
from jinja2 import nodes
from . import isolated_render
from .extensions.TimeExtension import TimeExtension
from .plugins import regex_replace, unixtime

JINJA2_MAX_RETURN_PAYLOAD_SIZE = 1024 * int(os.getenv("JINJA2_MAX_RETURN_PAYLOAD_SIZE_KB", 1024 * 10))

# What a template may be made of to be rendered in the application itself. Only what can't make something long out of
# something short, and can't go round: anything that is not named here, also what a later Jinja2 adds, is isolated.
_CHEAP_NODES = (
    nodes.Template, nodes.Output, nodes.TemplateData, nodes.Const, nodes.Name, nodes.Getattr, nodes.Getitem, nodes.Slice,
    nodes.If, nodes.CondExpr, nodes.Compare, nodes.Operand, nodes.And, nodes.Or, nodes.Not, nodes.Test, nodes.Keyword,
    nodes.Neg, nodes.Sub, nodes.Div, nodes.FloorDiv, nodes.ExtensionAttribute,
)
# Fine too, but they add up: what many of them together make is for the isolated render
_COUNTED_NODES = (nodes.Filter, nodes.Call, nodes.Add, nodes.Concat, nodes.List)
_MAX_COUNTED_NODES = 20
_CHEAP_FILTERS = frozenset((
    'abs', 'capitalize', 'count', 'd', 'default', 'e', 'escape', 'first', 'float', 'int', 'last', 'length', 'lower',
    'random', 'safe', 'striptags', 'title', 'trim', 'truncate', 'upper', 'urlencode',
))
# A date format with a width in it (%99999d) is as long as it says
_DATE_FORMAT_WIDTH = re.compile(r'%[^a-zA-Z%]*\d')


class LimitedSandboxedEnvironment(jinja2.sandbox.ImmutableSandboxedEnvironment):
    """The sandbox. Nothing but parse() may be used on it with a template that is not is_cheap(): Jinja2 works out
    {{ "a" * 10000000000 }} when it compiles the template already."""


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


def is_cheap(ast) -> bool:
    """Whether this parsed template can be rendered in the application, see _CHEAP_NODES"""
    counted, to_do = 0, [ast]
    while to_do:
        node = to_do.pop()
        if isinstance(node, _COUNTED_NODES):
            # a ~ b ~ c and [a, b, c] are one node each, with everything in it
            counted += max(1, len(getattr(node, 'nodes', None) or getattr(node, 'items', None) or ()))
            if counted > _MAX_COUNTED_NODES:
                return False
        elif not isinstance(node, _CHEAP_NODES):
            return False

        if isinstance(node, nodes.Filter) and node.name not in _CHEAP_FILTERS:
            return False
        if isinstance(node, nodes.Call):
            # {{ diff(lines=5) }}, {% now 'UTC', '%Y' %}, {{ range(1, 9)|random }} - with what is typed in the template
            # only, a page's text as the date format could be anything. Not the functions of Jinja2, or methods of a text
            if isinstance(node.node, nodes.Name):
                if node.node.name in jinja2.defaults.DEFAULT_NAMESPACE and node.node.name != 'range':
                    return False
            elif not isinstance(node.node, nodes.ExtensionAttribute):
                return False
            given = [*node.args, *(keyword.value for keyword in node.kwargs)]
            if node.dyn_args or node.dyn_kwargs or not all(isinstance(value, nodes.Const) for value in given):
                return False
            if any(isinstance(value.value, str) and _DATE_FORMAT_WIDTH.search(value.value) for value in given):
                return False

        to_do.extend(node.iter_child_nodes())
    return True


def needs_process(template_str) -> bool:
    """Whether render() starts a process for this template, that takes it from 0.06 seconds and not 0.0005"""
    try:
        return not is_cheap(create_jinja_env().parse(template_str))
    except jinja2.TemplateSyntaxError:
        return False


def render_here(template_str, args, max_size=None) -> str:
    """Render in this process, stopping where the output has reached max_size (what is there is returned). For our own
    templates, the ones that are is_cheap(), and in the process of isolated_render.py"""
    max_size = max_size or JINJA2_MAX_RETURN_PAYLOAD_SIZE
    deadline = time.monotonic() + isolated_render.JINJA2_MAX_RENDER_SECONDS
    pieces, size = [], 0
    # Piece by piece: render() makes all of it first, however much that is
    for piece in create_jinja_env().from_string(template_str).generate(args):
        pieces.append(piece)
        size += len(piece)
        if size >= max_size:
            break
        if time.monotonic() > deadline:
            raise jinja2.sandbox.SecurityError(
                f"Template took longer than {isolated_render.JINJA2_MAX_RENDER_SECONDS} seconds to render")
    return ''.join(pieces)[:max_size]


def undeclared_here(template_str, known) -> set:
    from jinja2.meta import find_undeclared_variables
    env = create_jinja_env()
    env.globals.update(dict.fromkeys(known))
    return find_undeclared_variables(env.parse(template_str))


def _for_isolated(value, keep_callable):
    """A value as it can be sent to the other process. The tokens that are a text and can be called as well
    ({{ diff(lines=5) }}) stay that when the template calls anything, it costs the process the import of their module"""
    from changedetectionio.notification_service import FormattableToken
    if value is None or type(value) in (str, int, float, bool):
        return value
    if isinstance(value, FormattableToken) and keep_callable:
        return value
    if isinstance(value, dict):
        return {k: _for_isolated(v, keep_callable) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_for_isolated(v, keep_callable) for v in value]
    if isinstance(value, (int, float)):
        return value
    return str(value)


def _args_for_isolated(ast, args):
    """Only what the template has the name of, a notification's tokens have the whole page in them a few times"""
    names = {node.name for node in ast.find_all(nodes.Name)}
    keep_callable = any(not isinstance(call.node, nodes.Getattr) and getattr(call.node, 'name', '') not in jinja2.defaults.DEFAULT_NAMESPACE
                        for call in ast.find_all(nodes.Call))
    return {name: _for_isolated(value, keep_callable) for name, value in args.items() if name in names}


# This is used for notifications etc, so actually it's OK to send custom HTML such as <a href> etc, but it should limit what data is available.
# (Which also limits available functions that could be called)
def render(template_str, **args: t.Any) -> str:
    ast = create_jinja_env().parse(template_str)
    if is_cheap(ast):
        return render_here(template_str, args)
    return isolated_render.run_isolated('render', template_str, _args_for_isolated(ast, args), JINJA2_MAX_RETURN_PAYLOAD_SIZE)


def find_undeclared(template_str, known) -> set:
    """The names a template uses that are not in known. Jinja2 compiles the template for that, so it has the same limits"""
    if is_cheap(create_jinja_env().parse(template_str)):
        return undeclared_here(template_str, known)
    return set(isolated_render.run_isolated('undeclared', template_str, list(known), 0))


def render_fully_escaped(content):
    """
    Escape HTML content safely.

    MEMORY LEAK FIX: Use markupsafe.escape() directly instead of creating
    Jinja2 environments (was causing 1M+ compilations per page load).
    Simpler, faster, and no concerns about environment state.
    """
    from markupsafe import escape
    return str(escape(content))

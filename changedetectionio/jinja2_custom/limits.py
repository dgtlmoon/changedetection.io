"""
How much work, memory and output one render of a template may be.

The sandbox keeps a template away from the application, it does not keep it from being a lot of work: nested loops,
"a" * 10000000000, a text added to itself 30 times, 9 ** 9 ** 9. Whoever writes the templates is the installation's
own user (anybody when no password is set), so these are limits against running the whole instance out of memory, not
a jail (GHSA-rf2h-w485-whw7, GHSA-8x7r-2g5q-7q7h, GHSA-q7g5-84g8-3cjr).

A template makes things in a few places only, LimitedSandboxedEnvironment has each of them go through here:

- operators, "~" and everything that is put together of pieces (macros, {% set %} blocks)
- filters and calls. How long the result of the ones that can make something long out of something short will be is
  worked out beforehand (_filter_size, _method_size): "a"|center(10000000000) is one operation, after it is too late
- lists and dicts: one that is in another twice, 30 times over, is nothing in memory and has no end as text
- every round of a loop, for the time
"""
import os
import re
import time

from jinja2 import nodes
from jinja2.runtime import Macro, markup_join, str_join
from jinja2.sandbox import SandboxedEscapeFormatter, SandboxedFormatter, SecurityError, safe_range
from jinja2.utils import Namespace, generate_lorem_ipsum, pass_eval_context
from jinja2.visitor import NodeTransformer

JINJA2_MAX_RETURN_PAYLOAD_SIZE = 1024 * int(os.getenv("JINJA2_MAX_RETURN_PAYLOAD_SIZE_KB", 1024 * 10))
JINJA2_MAX_RENDER_SECONDS = int(os.getenv("JINJA2_MAX_RENDER_SECONDS", 30))
# All the range() of one render together, the sandbox's own limit is 100000 for each range() on its own
JINJA2_MAX_RANGE_ITERATIONS = 1_000_000
# What all the operations of one render may have made together, as a number of times the longest output. Each could
# be within its limit and be kept in a list
_MAX_MADE_TIMES_OUTPUT = 10
# 9 ** 9 ** 9 is one operation that never comes back, a number of this many bits is far past any real use
_MAX_NUMBER_BITS = 100_000
# About what one entry of a list takes, and one text of split()
_ENTRY_SIZE = 8
_PIECE_SIZE = 60

_CONTAINERS = (list, tuple, set, frozenset, dict, type({}.keys()), type({}.values()), type({}.items()))
_TEXT = (str, bytes)
# %5d, %-10.3s, %*d - the width and the precision
_PERCENT = re.compile(r'%(?:\([^)]*\))?[#0\- +_^]*(\*|\d+)?(?:\.(\*|\d+))?')


def _width(digits):
    return int(digits) if len(digits) < 12 else 10 ** 12


def _numbers(args, kwargs):
    return [a for a in (*args, *kwargs.values()) if isinstance(a, int)]


def _texts(args, kwargs):
    return [a for a in (*args, *kwargs.values()) if isinstance(a, _TEXT)]


def _longest(values):
    return max((len(v) for v in values), default=0)


class RenderBudget:
    """What one render has used up"""

    def __init__(self):
        self.deadline = time.monotonic() + JINJA2_MAX_RENDER_SECONDS
        self.range_iterations = 0
        self.made = 0

    def check_time(self):
        if time.monotonic() > self.deadline:
            raise SecurityError(f"Template took longer than {JINJA2_MAX_RENDER_SECONDS} seconds to render")

    def check_size(self, size):
        """Before something of this size is made"""
        if size > JINJA2_MAX_RETURN_PAYLOAD_SIZE:
            raise SecurityError("Template makes a text or list that is longer than its output may be")

    def check_number(self, bits):
        if bits > _MAX_NUMBER_BITS:
            raise SecurityError("Template makes a number that is too large")

    def add_made(self, size):
        self.check_time()
        self.made += size
        if self.made > JINJA2_MAX_RETURN_PAYLOAD_SIZE * _MAX_MADE_TIMES_OUTPUT:
            raise SecurityError("Template makes more texts and lists than one render may")

    def size_of(self, value):
        """The length of a text, or about the length a list or dict would have as text. Stops at the limit: what is in
        a list more than once counts every time, so that can be without end"""
        if isinstance(value, _TEXT):
            return len(value)
        if not isinstance(value, (*_CONTAINERS, Namespace)):
            return 0
        size, seen, to_do = 0, 0, [iter((value,))]
        while to_do:
            for item in to_do[-1]:
                seen += 1
                if not seen % 10000:
                    self.check_time()
                size += _ENTRY_SIZE
                if isinstance(item, _TEXT):
                    size += len(item)
                elif isinstance(item, int):
                    size += item.bit_length() // 3
                elif isinstance(item, Namespace):
                    to_do.append(iter((object.__getattribute__(item, '_Namespace__attrs'),)))
                elif isinstance(item, dict):
                    to_do.append(part for pair in item.items() for part in pair)
                elif isinstance(item, _CONTAINERS):
                    to_do.append(iter(item))
                self.check_size(size)
                if to_do and isinstance(item, (*_CONTAINERS, Namespace)):
                    break
            else:
                to_do.pop()
        return size

    def check_containers(self, values):
        for value in values:
            if not isinstance(value, _TEXT):
                self.size_of(value)

    def check_made(self, made, made_from=()):
        """After an operation: what it made, and what of (a text that came in too long from outside is let through)"""
        if isinstance(made, int):
            self.check_number(made.bit_length())
        size = self.size_of(made)
        if size > _longest(v for v in made_from if isinstance(v, _TEXT)):
            self.check_size(size)
        self.add_made(size)
        return made

    def counted_range(self, *args):
        """range() for a template: every item handed out counts, also when the same range is gone through again"""
        numbers = safe_range(*args)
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
                        raise SecurityError(f"Template went through more than {JINJA2_MAX_RANGE_ITERATIONS} items of range()")
                    if not budget.range_iterations % 1000:
                        budget.check_time()
                    yield number

        return CountedRange()


class TimedLoop:
    """What a {% for %} goes through, with a look at the time every so many rounds"""

    def __init__(self, iterable, budget):
        self.iterable = iterable
        self.budget = budget

    def __len__(self):
        return len(self.iterable)

    def __iter__(self):
        self.budget.check_time()
        for i, item in enumerate(self.iterable, 1):
            if not i % 1000:
                self.budget.check_time()
            yield item


class SendThroughLimits(NodeTransformer):
    """Puts the limit_* of the environment around the parts of a template that have no hook in the sandbox"""

    def _limited(self, name, node, *args):
        return nodes.Call(nodes.EnvironmentAttribute(name), list(args), [], None, None, lineno=node.lineno)

    def visit_For(self, node):
        self.generic_visit(node)
        node.iter = self._limited('limit_loop', node, node.iter)
        return node

    def visit_Concat(self, node):
        self.generic_visit(node)
        return self._limited('limit_join', node, *node.nodes)

    def visit_List(self, node):
        self.generic_visit(node)
        return self._limited('limit_container', node, node)

    visit_Dict = visit_List

    def visit_Tuple(self, node):
        # The names of {% for key, value in .. %} and {% set a, b = .. %} are one too
        return self.visit_List(node) if node.ctx == 'load' else node


class _LimitedFormatter:
    """str.format(): the width of each {:>10}, and the length of them together"""
    made = 0

    def format_field(self, value, format_spec):
        budget = self._env.budget
        budget.check_containers([value])
        budget.check_size(sum(_width(digits) for digits in re.findall(r'\d+', format_spec)))
        text = super().format_field(value, format_spec)
        self.made += len(text)
        budget.check_size(self.made)
        return text

    def convert_field(self, value, conversion):
        self._env.budget.check_containers([value])
        return super().convert_field(value, conversion)


class LimitedFormatter(_LimitedFormatter, SandboxedFormatter):
    pass


class LimitedEscapeFormatter(_LimitedFormatter, SandboxedEscapeFormatter):
    pass


def _percent_size(template, values, budget):
    """At most how long template % values is"""
    if isinstance(template, bytes):
        template = template.decode('latin-1')
    fields = _PERCENT.findall(template)
    given = values if isinstance(values, tuple) else (values,)
    numbers = [abs(v) for v in given if isinstance(v, int)]
    widths = sum(max(numbers, default=0) if width == '*' else _width(width) for field in fields for width in field if width)
    longest = max((budget.size_of(v) for v in (values.values() if isinstance(values, dict) else given)), default=0)
    return len(template) + widths + len(fields) * longest


def _strftime_size(texts):
    """glibc takes a width in %10d of a date format too"""
    return sum(_width(width) for text in texts if isinstance(text, str) for field in _PERCENT.findall(text) for width in field
               if width.isdigit())


def _method_size(method, args, kwargs, budget):
    """At most how long what a method of a text (or number, date) gives back is, for those where that isn't about the
    length of the text itself"""
    name, owner = getattr(method, '__name__', ''), getattr(method, '__self__', None)
    numbers, texts = _numbers(args, kwargs), _texts(args, kwargs)
    if name == 'to_bytes':
        return max(numbers, default=0)
    if name in ('strftime', '_now', '_datetime'):
        return _strftime_size(texts)
    if not isinstance(owner, _TEXT):
        return 0
    if name in ('center', 'ljust', 'rjust', 'zfill'):
        return max(numbers, default=0)
    if name == 'expandtabs':
        return len(owner) + owner.count('\t' if isinstance(owner, str) else b'\t') * max(numbers, default=8)
    if name == 'replace' and len(texts) == 2 and all(type(t) is bytes for t in texts) == isinstance(owner, bytes):
        return len(owner) + owner.count(texts[0]) * len(texts[1])
    if name == 'join' and args and isinstance(args[0], (list, tuple)):
        return budget.size_of(args[0]) + len(args[0]) * len(owner)
    if name == 'translate' and args and isinstance(args[0], dict):
        return len(owner) * max(1, _longest(v for v in args[0].values() if isinstance(v, _TEXT)))
    return 0


def _pieces_size(method, args, kwargs):
    """About what the list of split() takes, that is far more than the text it was made of"""
    owner = getattr(method, '__self__', None)
    if not isinstance(owner, _TEXT) or getattr(method, '__name__', '') not in ('split', 'rsplit', 'splitlines'):
        return 0
    separators = [t for t in _texts(args, kwargs) if t and isinstance(t, bytes) == isinstance(owner, bytes)]
    return _PIECE_SIZE * ((owner.count(separators[0]) if separators else len(owner) // 2) + 1)


def _filter_size(name, value, args, kwargs, budget):
    """At most how long what a filter gives back is, for those where that isn't about the length of the value itself"""
    numbers, texts = _numbers(args, kwargs), _texts(args, kwargs)
    longest_text = _longest(texts)
    text = value if isinstance(value, str) else ''
    if name == 'center':
        return max(numbers, default=0)
    if name == 'indent':
        return len(text) + (text.count('\n') + 1) * max([longest_text, *numbers, 4])
    if name == 'replace':
        old, new = (texts + ['', ''])[:2] if len(texts) > 1 else ('', '')
        return len(text) + (text.count(old) * len(new) if isinstance(old, str) else 0)
    if name == 'format':
        return _percent_size(text, args or kwargs, budget)
    if name == 'join' and isinstance(value, (list, tuple)):
        return budget.size_of(value) + len(value) * longest_text
    if name == 'wordwrap':
        return len(text) + (len(text) // max(1, min(numbers, default=79)) + text.count('\n') + 1) * longest_text
    if name == 'urlize':
        return len(text) + (text.count('.') + text.count(':')) * sum(len(t) for t in texts)
    if name == 'tojson':
        return budget.size_of(value) * max([1, *numbers])
    if name in ('batch', 'slice'):
        return _PIECE_SIZE * max(numbers, default=0)
    if name == 'unixtime':
        return _strftime_size(texts)
    return 0


class LimitedFilters(dict):
    """The filters of an environment, each one asked for goes through the limits"""

    def __init__(self, filters, environment):
        super().__init__(filters)
        self.environment = environment
        self.limited = {}

    def get(self, name, default=None):
        return self[name] if name in self else default

    def __getitem__(self, name):
        if name not in self.limited:
            self.limited[name] = self._limit(name, super().__getitem__(name))
        return self.limited[name]

    def __setitem__(self, name, function):
        self.limited.pop(name, None)
        super().__setitem__(name, function)

    def _limit(self, name, function):
        from functools import wraps
        environment = self.environment
        # These are given the environment or the context before the value
        first = 1 if getattr(function, 'jinja_pass_arg', None) is not None else 0

        # wraps() keeps that mark
        @wraps(function)
        def limited(*args, **kwargs):
            budget = environment.budget
            budget.check_time()
            before, value, args = args[:first], args[first] if len(args) > first else None, args[first + 1:]
            if name == 'join' and not isinstance(value, (*_TEXT, list, tuple)) and hasattr(value, '__iter__'):
                value = list(value)
            budget.check_containers([value, *args, *kwargs.values()])
            if name == 'round' and any(abs(n) > 1000 for n in _numbers(args, kwargs)):
                raise SecurityError("Template rounds to too many digits")
            budget.check_size(_filter_size(name, value, args, kwargs, budget))
            if name in ('list', 'sort', 'batch', 'slice', 'unique') and isinstance(value, str):
                budget.add_made(_ENTRY_SIZE * len(value))
            return budget.check_made(function(*before, value, *args, **kwargs), [value, *args, *kwargs.values()])

        return limited


class LimitsMixin:
    """The limits of one render at every place where a template makes something. An environment is for one render."""

    # Looked at before they are done (and so not worked out when the template is compiled either)
    intercepted_binops = frozenset(['+', '*', '**', '%'])

    def __init__(self, *args, **kwargs):
        self.budget = RenderBudget()
        super().__init__(*args, **kwargs)
        self.filters = LimitedFilters(self.filters, self)

    def _generate(self, source, *args, **kwargs):
        return super()._generate(SendThroughLimits().visit(source), *args, **kwargs)

    # What SendThroughLimits puts in a template

    def limit_loop(self, iterable):
        return TimedLoop(iterable, self.budget)

    def limit_container(self, container):
        self.budget.add_made(self.budget.size_of(container))
        return container

    @pass_eval_context
    def limit_join(self, eval_ctx, *parts):
        self.budget.check_containers(parts)
        self.budget.check_size(sum(self.budget.size_of(part) for part in parts))
        return self.budget.check_made((markup_join if eval_ctx.autoescape else str_join)(parts))

    def concat(self, pieces):
        """The pieces of a macro, a {% set %} block.."""
        pieces = list(pieces)
        size = sum(len(piece) for piece in pieces)
        self.budget.check_size(size)
        self.budget.add_made(size)
        return ''.join(pieces)

    def finalize_output(self, value):
        self.budget.check_containers([value])
        return value

    # What the sandbox has a hook for

    def call_binop(self, context, operator, left, right):
        budget = self.budget
        budget.check_containers((left, right))
        if operator == '*':
            for repeated, times in ((left, right), (right, left)):
                if isinstance(repeated, (*_TEXT, list, tuple)) and isinstance(times, int):
                    if len(repeated) * times > JINJA2_MAX_RETURN_PAYLOAD_SIZE:
                        raise SecurityError("Template repeats a text or list more often than its output may be long")
            if isinstance(left, int) and isinstance(right, int):
                budget.check_number(left.bit_length() + right.bit_length())
        elif operator == '**':
            if isinstance(left, int) and isinstance(right, int) and right > 0:
                budget.check_number(max(left.bit_length(), 1) * right)
        elif operator == '+' and isinstance(left, (*_TEXT, list, tuple)):
            budget.check_size(budget.size_of(left) + budget.size_of(right))
        elif operator == '%' and isinstance(left, _TEXT):
            budget.check_size(_percent_size(left, right, budget))
        return budget.check_made(super().call_binop(context, operator, left, right), (left, right))

    def wrap_str_format(self, value):
        if super().wrap_str_format(value) is None:
            return None
        text = value.__self__
        formatter = LimitedEscapeFormatter(self, escape=text.escape) if hasattr(text, '__html__') else LimitedFormatter(self)

        def limited_format(*args, **kwargs):
            if value.__name__ == 'format_map':
                args, kwargs = (), args[0]
            return type(text)(formatter.vformat(text, args, kwargs))

        return limited_format

    def call(self, context, obj, /, *args, **kwargs):
        budget = self.budget
        budget.check_time()
        if getattr(obj, '__self__', None) is self and getattr(obj, '__name__', '').startswith('limit_'):
            return super().call(context, obj, *args, **kwargs)
        if getattr(obj, '__name__', '') == 'join' and args and not isinstance(args[0], (*_TEXT, list, tuple)) \
                and hasattr(args[0], '__iter__'):
            args = (list(args[0]), *args[1:])
        given = (*args, *kwargs.values())
        budget.check_containers(given)
        if obj is generate_lorem_ipsum:
            words = [abs(n) for n in _numbers(args, kwargs)] or [1]
            # so many paragraphs of so many words (100 when not given)
            budget.check_size(_ENTRY_SIZE * max(words) * max([100, *sorted(words)[:-1]]))
        budget.check_size(_method_size(obj, args, kwargs, budget))
        budget.add_made(_pieces_size(obj, args, kwargs))
        made = super().call(context, obj, *args, **kwargs)
        # What a macro made was counted when its pieces were put together
        return made if isinstance(obj, Macro) else budget.check_made(made, (getattr(obj, '__self__', None), *given))

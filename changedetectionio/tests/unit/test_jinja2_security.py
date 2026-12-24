#!/usr/bin/env python3

# run from dir above changedetectionio/ dir
# python3 -m unittest changedetectionio.tests.unit.test_jinja2_security

import gc
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

import jinja2
import pytest
from changedetectionio import jinja2_custom as safe_jinja
from changedetectionio.jinja2_custom import isolated_render, safe_jinja as module
from changedetectionio.notification_service import NotificationContextData


# mostly
class TestJinja2SSTI(unittest.TestCase):

    def test_exception(self):
        import jinja2

        # Where sandbox should kick in
        attempt_list = [
            "My name is {{ self.__init__.__globals__.__builtins__.__import__('os').system('id') }}",
            "{{ self._TemplateReference__context.cycler.__init__.__globals__.os }}",
            "{{ self.__init__.__globals__.__builtins__.__import__('os').popen('id').read() }}",
            "{{cycler.__init__.__globals__.os.popen('id').read()}}",
            "{{joiner.__init__.__globals__.os.popen('id').read()}}",
            "{{namespace.__init__.__globals__.os.popen('id').read()}}",
            "{{ ''.__class__.__mro__[2].__subclasses__()[40]('/tmp/hello.txt', 'w').write('Hello here !') }}",
            "My name is {{ self.__init__.__globals__ }}",
            "{{ dict.__base__.__subclasses__() }}"
        ]
        for attempt in attempt_list:
            with self.assertRaises(jinja2.exceptions.SecurityError):
                safe_jinja.render(attempt)

    def test_exception_debug_calls(self):
        import jinja2
        # Where sandbox should kick in - configs and debug calls
        attempt_list = [
            "{% debug %}",
        ]
        for attempt in attempt_list:
            # Usually should be something like 'Encountered unknown tag 'debug'.'
            with self.assertRaises(jinja2.exceptions.TemplateSyntaxError):
                safe_jinja.render(attempt)

    # https://book.hacktricks.xyz/pentesting-web/ssti-server-side-template-injection/jinja2-ssti#accessing-global-objects
    def test_exception_empty_calls(self):
        import jinja2
        attempt_list = [
            "{{config}}",
            "{{ debug }}"
            "{{[].__class__}}",
        ]
        for attempt in attempt_list:
            self.assertEqual(len(safe_jinja.render(attempt)), 0, f"string test '{attempt}' is correctly empty")

    def test_jinja2_escaped_html(self):
        x = safe_jinja.render_fully_escaped('woo <a href="https://google.com">dfdfd</a>')
        self.assertEqual(x, "woo &lt;a href=&#34;https://google.com&#34;&gt;dfdfd&lt;/a&gt;")


@pytest.mark.parametrize("text", [
    'https://example.com/{{watch_url}}',
    'https://example.com/{% if foo %}bar{% endif %}',
    "https://example.com/{% now 'Europe/Berlin', '%Y' %}",
    '{%- if foo -%}',
    '{%+ if foo +%}',
])
def test_jinja2_marker_pattern_true_positives(text):
    from changedetectionio.jinja2_custom import JINJA2_MARKER_PATTERN
    assert JINJA2_MARKER_PATTERN.search(text)


@pytest.mark.parametrize("text", [
    '',
    'https://example.com/api?q={%22key%22:1}',
])
def test_jinja2_marker_pattern_false_positives(text):
    from changedetectionio.jinja2_custom import JINJA2_MARKER_PATTERN
    assert not JINJA2_MARKER_PATTERN.search(text)


# A text, list or number that grows without end, in every way a template has for it (GHSA-q7g5-84g8-3cjr)
_DOUBLED = "{% set ns = namespace(x='a' * 1000) %}{% for i in range(40) %}{% set ns.x = REPLACE %}{% endfor %}{{ ns.x|length }}"
_DOUBLED_LIST = "{% set ns = namespace(x=[1]) %}{% for i in range(40) %}{% set ns.x = [ns.x, ns.x] %}{% endfor %}{{ ns.x }}"
_LONG = "{% set b = 'a' * 900000 %}"
GROWING_TEMPLATES = [_DOUBLED.replace('REPLACE', doubling) for doubling in (
    'ns.x + ns.x', 'ns.x ~ ns.x', '[ns.x, ns.x]|join', "''.join([ns.x, ns.x])", "'%s%s'|format(ns.x, ns.x)",
    "'%s%s' % (ns.x, ns.x)", "'{0}{0}'.format(ns.x)", "ns.x|replace('a', 'aa')", "ns.x.replace('a', 'aa')",
    "ns.x|map('replace', 'a', 'aa')|join")] + [
    _DOUBLED.replace('{% set ns.x = REPLACE %}', '{% set y %}{{ ns.x }}{{ ns.x }}{% endset %}{% set ns.x = y %}'),
    '{% macro m(t) %}{{ t }}{{ t }}{% endmacro %}' + _DOUBLED.replace('REPLACE', 'm(ns.x)'),
    _DOUBLED_LIST, _DOUBLED_LIST.replace('[ns.x, ns.x]', "{'a': ns.x, 'b': ns.x}"), _DOUBLED_LIST.replace('[ns.x, ns.x]', '(ns.x, ns.x)'),
    _LONG + "{{ b|replace('a', b) }}", _LONG + "{{ b.translate({97: b}) }}", _LONG + "{{ b|list|join(b) }}", _LONG + "{{ [b] * 10000000000 }}",
    "{{ 'a' * 9999999999 }}", "{{ 9999999999 * 'a' }}", "{{ [1, 2] * 9999999999 }}",
    "{{ 'a'|center(9999999999) }}", "{{ 'a'.center(9999999999) }}", "{{ 'a'.ljust(9999999999) }}", "{{ 'a'.rjust(9999999999) }}",
    "{{ 'a'.zfill(9999999999) }}", "{{ '\\t'.expandtabs(2000000000) }}", "{{ 'a\\nb'|indent(9999999999) }}",
    "{{ [1]|tojson(indent=9999999999) }}", "{{ [1]|batch(9999999999, 'a')|list }}", "{{ lipsum(n=99999999) }}",
    "{{ (5).to_bytes(9999999999) }}", "{{ '%1999999999d' % 1 }}", "{{ '%*d' % (1999999999, 1) }}", "{{ '%1999999999d'|format(1) }}",
    "{{ '{:>9999999999}'.format('a') }}", "{{ '{:>{w}}'.format('a', w=9999999999) }}", "{{ '{x:>9999999999}'.format_map({'x': 1}) }}",
]
# No memory, but no end either
ENDLESS_TEMPLATES = [
    '{% for i in range(100000) %}{% for j in range(100000) %}{% endfor %}{% endfor %}',
    '{% set r = range(100000) %}{% for i in r %}{% for j in r %}{% endfor %}{% endfor %}',
    '{% macro m(n) %}{% if n > 0 %}{{ m(n - 1) }}{{ m(n - 1) }}{% endif %}{% endmacro %}{{ m(40) }}',
    "{% set b = 'a' * 100000 %}{% for i in b %}{% for j in b %}{% endfor %}{% endfor %}",
    '{{ 9 ** (9 ** 9) }}', '{{ (9 ** 9) ** (9 ** 9) }}',
]
CHEAP_TEMPLATES = [
    '', 'no template', '{{ watch_url }} changed\n{{ diff }}', '{{ diff(lines=5, added_only=true) }}', '{{ restock.price }}',
    "{{ change_datetime(format='%Y-%m-%d %H:%M') }}", '{% if watch_title %}{{ watch_title|upper }}{% else %}{{ watch_url }}{% endif %}',
    "{{ llm_summary|default('none')|truncate(200) }}", '{{ watch_url|urlencode }}', '{% if llm_summary is defined %}x{% endif %}', '{{ diff[:100] }}',
    "{% now 'Europe/Berlin', '%Y-%m-%d' %}", "{% now 'utc' - 'days=1', '%d' %}", '{{ range(1, 999)|random }}',
]


def _memory_kb(field):
    with open('/proc/self/status') as f:
        return next(int(line.split()[1]) for line in f if line.startswith(field + ':'))


def _children():
    found = []
    for task in os.listdir('/proc/self/task'):
        with open(f'/proc/self/task/{task}/children') as f:
            found += f.read().split()
    return set(found)


@pytest.mark.parametrize('template', GROWING_TEMPLATES + ENDLESS_TEMPLATES)
def test_heavy_template_never_runs_in_the_application(template):
    ast = module.create_jinja_env().parse(template)
    assert not module.is_cheap(ast)


@pytest.mark.parametrize('template', CHEAP_TEMPLATES)
def test_everyday_template_needs_no_process(template):
    with mock.patch.object(isolated_render, 'run_isolated', side_effect=AssertionError("not isolated")):
        safe_jinja.render(template, **NotificationContextData({'llm_summary': 'It changed'}))


@pytest.mark.parametrize('template', [
    # What a page says could be anything as a date format, and many small ones add up
    "{% now 'UTC', triggered_text %}", "{{ change_datetime(format=triggered_text) }}", "{{ change_datetime(format='%99999d') }}",
    "{% now 'UTC', '%_99999d' %}", '{{ ' + '~'.join(['diff'] * 50) + ' }}', '{{ [' + ','.join(['diff'] * 50) + '] }}', '{{ diff' + '|urlencode' * 50 + ' }}', "{{ ''.join }}{{ ''.join('a') }}",
    "{{ cycler('a') }}", "{{ diff|filter_of_a_later_version }}",
])
def test_what_is_not_known_to_be_cheap_is_isolated(template):
    assert not module.is_cheap(module.create_jinja_env().parse(template))


class TestJinja2RenderLimits(unittest.TestCase):
    """GHSA-rf2h-w485-whw7, GHSA-8x7r-2g5q-7q7h, GHSA-q7g5-84g8-3cjr: a template can be a lot of work without leaving the sandbox"""

    def test_ordinary_templates_are_as_before(self):
        rendered = safe_jinja.render(
            'Hi {{ who }} {{ 3 * 4 }} {{ "ab" * 3 }} {{ 2 ** 10 }} {{ 2.5 * 4 }} {{ 2 ** -1 }} '
            '{% for i in range(3) %}{{ i }}{% endfor %} {{ range(5)|list }} {{ range(10)[2] }} {{ range(4)|length }}',
            who='x')
        self.assertEqual(rendered, 'Hi x 12 ababab 1024 10.0 0.5 012 [0, 1, 2, 3, 4] 2 4')

    def test_isolated_render_gives_what_the_application_would(self):
        from changedetectionio.notification_service import FormattableDiff, FormattableTimestamp
        args = {
            'diff': FormattableDiff('one\ntwo', 'one\n<b>2</b>\nthree', escape_output=True), 'change_datetime': FormattableTimestamp(1700000000),
            'restock': {'price': 1.5, 'in_stock': True, 'other': [1, None]}, 'watch_title': 'Žluťoučký 😀 \ud800', 'nothing': None,
        }
        for template in (
                '{% for line in diff.splitlines() %}{{ loop.index }}/{{ loop.length }} {{ line }};{% endfor %}',
                '{% for i in [1] %}{{ diff(lines=1) }}|{{ diff(added_only=true) }}|{{ diff }}{% endfor %}',
                '{% set d = diff %}{{ d(lines=1) }}', "{% set c = change_datetime %}{{ c(format='%Y') }}",
                '{% for k, v in restock.items() %}{{ k }}={{ v }} {% endfor %}{{ restock }}', '{% for c in watch_title %}{{ c }}{% endfor %}',
                '{% set x = nothing %}{{ x }}{{ missing }}{{ restock.price * 2 }}', "{{ 'line one'|regex_replace('line (\\w+)', '<\\\\1>') }}",
                "{{ '1700000000'|unixtime('%Y') }}"):
            with self.subTest(template=template):
                self.assertFalse(module.is_cheap(module.create_jinja_env().parse(template)))
                self.assertEqual(safe_jinja.render(template, **args), module.render_here(template, args))

    def test_errors_are_the_same_from_either_side(self):
        for template in ('{{ 1|nofilter }}', '{% for i in [1] %}\n{{ 1|nofilter }}{% endfor %}', '{% for i in [1] %}{{ 1 / 0 }}{% endfor %}',
                         "{% for i in [1] %}{{ ''.__class__.__mro__ }}{% endfor %}", '{% for i in [1] %}{{ nothing.of.it }}{% endfor %}',
                         "{% for i in [1] %}{{ 'é'.encode('ascii') }}{% endfor %}", '{% for i in 5 %}{% endfor %}', '{% for %}'):
            with self.subTest(template=template):
                with self.assertRaises(Exception) as here:
                    module.render_here(template, {})
                with self.assertRaises(Exception) as isolated:
                    safe_jinja.render(template)
                self.assertIn(str(here.exception), str(isolated.exception))
                if not isinstance(here.exception, UnicodeError):
                    self.assertIs(type(isolated.exception), type(here.exception))

    def test_output_stops_at_its_limit(self):
        seen = []

        class Note:
            def __str__(self):
                seen.append(1)
                return 'x' * 100

        with mock.patch.object(module, 'JINJA2_MAX_RETURN_PAYLOAD_SIZE', 1000):
            self.assertEqual(len(safe_jinja.render('{{ note }}' * 5000, note=Note())), 1000)
            self.assertLess(len(seen), 50, "The rest was never made")
            self.assertEqual(safe_jinja.render('{% for i in range(99999) %}{% for j in range(99999) %}x{% endfor %}{% endfor %}'), 'x' * 1000)

    def test_endless_templates_are_stopped(self):
        with mock.patch.object(isolated_render, 'JINJA2_MAX_RENDER_SECONDS', 1):
            for template in ENDLESS_TEMPLATES[2:5]:
                started = time.time()
                with self.assertRaises(jinja2.exceptions.SecurityError, msg=template):
                    safe_jinja.render(template)
                self.assertLess(time.time() - started, 5)

    def test_process_has_nothing_of_the_environment(self):
        with mock.patch.dict(os.environ, {'SOME_PASSWORD': 'secret'}), mock.patch.object(subprocess, 'run', wraps=subprocess.run) as run:
            self.assertEqual(safe_jinja.render('{% for i in [1] %}x{% endfor %}'), 'x')
        self.assertNotIn('SOME_PASSWORD', run.call_args.kwargs['env'])

    def test_only_so_many_at_once(self):
        most, lock, now = [0], threading.Lock(), [0]
        original = subprocess.run

        def counted(*args, **kwargs):
            with lock:
                now[0] += 1
                most[0] = max(most[0], now[0])
            try:
                return original(*args, **kwargs)
            finally:
                with lock:
                    now[0] -= 1

        with mock.patch.object(subprocess, 'run', counted):
            threads = [threading.Thread(target=safe_jinja.render, args=('{% for i in range(9) %}{{ i }}{% endfor %}',)) for _ in range(8)]
            [thread.start() for thread in threads]
            [thread.join() for thread in threads]
        self.assertEqual(most[0], isolated_render._MAX_PROCESSES)

    def test_url_with_a_template_that_grows_is_refused(self):
        from changedetectionio.validate_url import is_safe_valid_url
        url = "https://example.com/{% set ns=namespace(x='ab') %}{% for i in range(REPLACE) %}{% set ns.x=ns.x~ns.x %}{% endfor %}{{ ns.x }}"
        self.assertTrue(is_safe_valid_url(url.replace('REPLACE', '3')))
        self.assertFalse(is_safe_valid_url(url.replace('REPLACE', '40')))

    def test_unknown_tokens_are_found_without_compiling_here(self):
        self.assertEqual(module.find_undeclared('{{ a }}{{ b }}', ['a']), {'b'})
        self.assertEqual(module.find_undeclared('{% for i in a %}{{ i }}{{ b }}{% endfor %}', ['a']), {'b'})
        with mock.patch.object(module, 'undeclared_here', side_effect=AssertionError("Jinja2 works the text out when it compiles this")):
            self.assertEqual(module.find_undeclared("{{ 'a' * 9999999999 }}{{ b }}", []), {'b'})


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason="Only Linux limits the memory of a process")
class TestJinja2MemoryIsReleased(unittest.TestCase):

    def setUp(self):
        # What is loaded once and stays
        safe_jinja.render('{% for i in [1] %}{{ diff }}{% endfor %}', diff='x')
        gc.collect()
        self.children, self.files = _children(), len(os.listdir('/proc/self/fd'))
        with open('/proc/self/clear_refs', 'w') as f:
            f.write('5')  # The peak starts again from here
        self.before = _memory_kb('VmRSS')

    def assert_nothing_is_left(self, peak_mb, left_mb):
        self.assertEqual(_children(), self.children, "No process is left, running or ended")
        self.assertEqual(len(os.listdir('/proc/self/fd')), self.files, "No pipe is left open")
        self.assertLess(_memory_kb('VmHWM') - self.before, peak_mb * 1024, "The most the application used meanwhile")
        gc.collect()
        self.assertLess(_memory_kb('VmRSS') - self.before, left_mb * 1024, "What the application still has afterwards")

    def test_growing_templates_take_nothing_from_the_application(self):
        for template in GROWING_TEMPLATES:
            with self.subTest(template=template), mock.patch.object(isolated_render, 'JINJA2_MAX_RENDER_SECONDS', 2), \
                    mock.patch.object(isolated_render, 'JINJA2_MAX_RENDER_MEMORY_MB', 64):
                with self.assertRaises(Exception) as refused:
                    safe_jinja.render(template)
                self.assertIsInstance(refused.exception, (jinja2.exceptions.SecurityError, OverflowError, ValueError))
        self.assert_nothing_is_left(peak_mb=10, left_mb=10)

    def test_room_that_the_container_has_left(self):
        files = {'memory.max': '262144000', 'memory.current': '200000000', 'memory.stat': 'anon 1\ninactive_file 50000000\nfile 2'}

        def read(path, *args):
            return mock.mock_open(read_data=files[os.path.basename(path)])()

        with mock.patch.object(isolated_render, 'open', read, create=True):
            self.assertEqual(isolated_render._room_in_container(), 262144000 - 150000000)
            files['memory.current'] = '400000000'
            self.assertEqual(isolated_render._room_in_container(), 0)
            files['memory.max'] = 'max'
            self.assertIsNone(isolated_render._room_in_container())
        with mock.patch.object(isolated_render, 'open', side_effect=FileNotFoundError, create=True):
            self.assertIsNone(isolated_render._room_in_container())

    def test_stopped_at_the_time_limit(self):
        with mock.patch.object(isolated_render, 'JINJA2_MAX_RENDER_SECONDS', 0.5):
            for _ in range(5):
                with self.assertRaises(jinja2.exceptions.SecurityError):
                    safe_jinja.render(ENDLESS_TEMPLATES[0])
        self.assert_nothing_is_left(peak_mb=10, left_mb=10)

    def test_large_tokens_again_and_again(self):
        diff = 'x' * (5 * 1024 * 1024)
        for _ in range(20):
            self.assertEqual(len(safe_jinja.render('{% for i in [1] %}{{ diff }}{% endfor %}', diff=diff, unused=diff)), len(diff))
        # 20 renders of 5MB each way, what is there of it at any time is a few copies of one
        self.assert_nothing_is_left(peak_mb=60, left_mb=20)


if __name__ == '__main__':
    unittest.main()

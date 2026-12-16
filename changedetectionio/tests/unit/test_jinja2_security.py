#!/usr/bin/env python3

# run from dir above changedetectionio/ dir
# python3 -m unittest changedetectionio.tests.unit.test_jinja2_security

import unittest
import pytest
from changedetectionio import jinja2_custom as safe_jinja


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



class TestJinja2RenderLimits(unittest.TestCase):
    """GHSA-rf2h-w485-whw7, GHSA-8x7r-2g5q-7q7h: a template can be a lot of work without leaving the sandbox.
    The output was only cut to its limit after all of it had been made."""

    def test_ordinary_templates_are_as_before(self):
        rendered = safe_jinja.render(
            'Hi {{ who }} {{ 3 * 4 }} {{ "ab" * 3 }} {{ 2 ** 10 }} {{ 2.5 * 4 }} {{ 2 ** -1 }} '
            '{% for i in range(3) %}{{ i }}{% endfor %} {{ range(5)|list }} {{ range(10)[2] }} {{ range(4)|length }}',
            who='x')
        self.assertEqual(rendered, 'Hi x 12 ababab 1024 10.0 0.5 012 [0, 1, 2, 3, 4] 2 4')

    def test_repeating_and_powers_past_any_use_are_refused(self):
        import jinja2
        for template in ('{{ "a" * 10000000000 }}', '{{ 10000000000 * "a" }}', '{{ [1, 2] * 10000000000 }}',
                         '{% set big = 10000000000 %}{{ "a" * big }}',
                         '{{ 9 ** (9 ** 9) }}', '{{ (9 ** 9) ** (9 ** 9) }}'):
            with self.assertRaises(jinja2.exceptions.SecurityError, msg=template):
                safe_jinja.render(template)

    def test_output_stops_at_its_limit(self):
        import time
        from unittest import mock
        from changedetectionio.jinja2_custom import limits
        seen = []

        def note(i):
            seen.append(i)
            return 'x' * 100

        with mock.patch.object(limits, 'JINJA2_MAX_RETURN_PAYLOAD_SIZE', 1000):
            started = time.time()
            rendered = safe_jinja.render('{% for i in seq %}{% for j in seq %}{{ note(j) }}{% endfor %}{% endfor %}',
                                     seq=list(range(100000)), note=note)
        self.assertEqual(len(rendered), 1000)
        self.assertLess(len(seen), 50, "The rest of the 10,000,000,000 rounds was never made")
        self.assertLess(time.time() - started, 5)

    def test_loops_over_range_have_a_limit_for_the_whole_render(self):
        import jinja2
        for template in ('{% for i in range(100000) %}{% for j in range(100000) %}{% endfor %}{% endfor %}',
                         # One range() gone through again and again
                         '{% set r = range(100000) %}{% for i in r %}{% for j in r %}{% endfor %}{% endfor %}'):
            with self.assertRaises(jinja2.exceptions.SecurityError, msg=template):
                safe_jinja.render(template)

    def test_render_has_a_time_limit(self):
        import jinja2
        from unittest import mock
        from changedetectionio.jinja2_custom import limits
        with mock.patch.object(limits, 'JINJA2_MAX_RENDER_SECONDS', -1):
            with self.assertRaises(jinja2.exceptions.SecurityError):
                safe_jinja.render('{% for i in seq %}x{% endfor %}', seq=[1, 2, 3])


    def test_nothing_long_is_made_on_the_way(self):
        """GHSA-q7g5-84g8-3cjr - no output and few rounds, but a text (or list, or number) that grows without end.
        With a small limit, so that one that isn't refused any more fails here and doesn't take all the memory"""
        import jinja2
        from unittest import mock
        from changedetectionio.jinja2_custom import limits
        doubled = "{% set ns = namespace(x='a' * 100) %}{% for i in range(12) %}{% set ns.x = REPLACE %}{% endfor %}"
        doubled_list = "{% set ns = namespace(x=[1], y=[1]) %}{% for i in range(12) %}{% set ns.x = [ns.x, ns.x] %}{% endfor %}"
        long_text = "{% set b = 'a' * 9000 %}"
        templates = [doubled.replace('REPLACE', doubling) for doubling in (
            'ns.x + ns.x', 'ns.x ~ ns.x', '[ns.x, ns.x]|join', "''.join([ns.x, ns.x])", "'%s%s'|format(ns.x, ns.x)",
            "'%s%s' % (ns.x, ns.x)", "'{0}{0}'.format(ns.x)", "ns.x|replace('a', 'aa')", "ns.x.replace('a', 'aa')",
            "ns.x|map('replace', 'a', 'aa')|join")]
        templates += [
            doubled.replace('{% set ns.x = REPLACE %}', '{% set y %}{{ ns.x }}{{ ns.x }}{% endset %}{% set ns.x = y %}'),
            '{% macro m(t) %}{{ t }}{{ t }}{% endmacro %}' + doubled.replace('REPLACE', 'm(ns.x)'),
            doubled_list, doubled_list.replace('[ns.x, ns.x]', "{'a': ns.x, 'b': ns.x}"), doubled_list.replace('[ns.x, ns.x]', '(ns.x, ns.x)'),
            long_text + "{% set c = b|replace('a', b) %}",
            long_text + "{% set c = b.translate({97: b}) %}",
            long_text + "{% set c = ['a', 'a', 'a']|join(b) %}",
            long_text + "{% set c = [b] * 100 %}",
            long_text + "{% set c = [b, b]|string %}",
            long_text + "{% set c = range(100)|map('center', 9000)|list %}",
            "{% set c = 'a'|center(99999) %}", "{% set c = 'a'.center(99999) %}", "{% set c = 'a'.ljust(99999) %}",
            "{% set c = 'a'.rjust(99999) %}", "{% set c = 'a'.zfill(99999) %}", "{% set c = '\\t'.expandtabs(99999) %}",
            "{% set c = '\\t'.expandtabs(tabsize=99999) %}", "{% set c = 'a\\nb'|indent(99999) %}",
            "{% set c = [1]|tojson(indent=99999) %}", "{% set c = [1]|batch(99999, 'a')|list %}",
            "{% set c = [1]|slice(99999)|list %}", "{% set c = lipsum(n=99999) %}", "{% set c = (5).to_bytes(99999) %}",
            "{% set c = '%99999d' % 1 %}", "{% set c = '%*d' % (99999, 1) %}", "{% set c = '%.99999f'|format(1) %}",
            "{% set c = '{:>99999}'.format('a') %}", "{% set c = '{:>{w}}'.format('a', w=99999) %}",
            "{% set c = '{x:>99999}'.format_map({'x': 1}) %}", "{% now 'utc', '%99999d' %}", "{% set c = 0|unixtime('%99999d') %}",
            "{% set c = 1.5|round(99999) %}",
            "{% set ns = namespace(x=7) %}{% for i in range(20) %}{% set ns.x = ns.x * ns.x %}{% endfor %}",
        ]
        with mock.patch.object(limits, 'JINJA2_MAX_RETURN_PAYLOAD_SIZE', 10000):
            for template in templates:
                with self.subTest(template=template):
                    with self.assertRaises(jinja2.exceptions.SecurityError):
                        safe_jinja.render(template)

            # Each within the limit, not all of them together
            with self.assertRaises(jinja2.exceptions.SecurityError):
                safe_jinja.render("{% set ns = namespace(l=[]) %}{% for i in range(50) %}"
                                  "{% set ns.l = [('a' * 5000) ~ i] %}{% endfor %}")

    def test_time_limit_without_range_or_output(self):
        import jinja2
        import time
        from unittest import mock
        from changedetectionio.jinja2_custom import limits
        for template in ('{% macro m(n) %}{% if n > 0 %}{{ m(n - 1) }}{{ m(n - 1) }}{% endif %}{% endmacro %}{{ m(40) }}',
                         "{% set b = 'a' * 100000 %}{% for i in b %}{% for j in b %}{% endfor %}{% endfor %}"):
            with mock.patch.object(limits, 'JINJA2_MAX_RENDER_SECONDS', 0.3):
                started = time.time()
                with self.assertRaises(jinja2.exceptions.SecurityError, msg=template):
                    safe_jinja.render(template)
                self.assertLess(time.time() - started, 5)

    def test_url_with_a_template_that_grows_is_refused(self):
        from unittest import mock
        from changedetectionio.jinja2_custom import limits
        from changedetectionio.validate_url import is_safe_valid_url
        url = "https://example.com/{% set ns=namespace(x='a'*100) %}{% for i in range(REPLACE) %}{% set ns.x=ns.x~ns.x %}{% endfor %}"
        with mock.patch.object(limits, 'JINJA2_MAX_RETURN_PAYLOAD_SIZE', 10000):
            self.assertTrue(is_safe_valid_url(url.replace('REPLACE', '3')))
            self.assertFalse(is_safe_valid_url(url.replace('REPLACE', '12')))

    def test_templates_that_look_alike_are_fine(self):
        for template, expected in (
                ("{% set ns = namespace(t='') %}{% for i in range(5) %}{% set ns.t = ns.t ~ i ~ ',' %}{% endfor %}{{ ns.t }}", '0,1,2,3,4,'),
                ("{% for k, v in {'a': 1, 'b': [2, 3]}.items() %}{{ loop.index }}/{{ loop.length }}{{ k }}{{ v }} {% endfor %}", '1/2a1 2/2b[2, 3] '),
                ("{% for i in [1, 2, 3] if i > 1 %}{{ i }}{{ loop.last }}{% else %}none{% endfor %}", '2False3True'),
                ("{% for n in [{'t': 'a', 'c': [{'t': 'b'}]}] recursive %}{{ n.t }}{% if n.c %}{{ loop(n.c) }}{% endif %}{% endfor %}", 'ab'),
                ("{% set a, b = 1, 'x' %}{{ (a, b) }}{{ a ~ none ~ b }}", "(1, 'x')1Nonex"),
                ("{{ ['b', 'a']|sort|map('upper')|join(', ') }}{{ 'a'|center(5) }}{{ '%05.1f' % 2.25 }}{{ '{:,}'.format(1234) }}", 'A, B  a  002.21,234'),
                ("{{ 'line one'|regex_replace('line (\\w+)', '<\\\\1>') }}{{ 'aa'|regex_replace('a', 'b') }}", '<one>bb')):
            self.assertEqual(safe_jinja.render(template), expected, template)

        # What comes from outside and is already longer is cut where the output ends, as before
        long_diff = 'x' * (safe_jinja.JINJA2_MAX_RETURN_PAYLOAD_SIZE + 10)
        self.assertEqual(len(safe_jinja.render('{{ diff|upper }}', diff=long_diff)), safe_jinja.JINJA2_MAX_RETURN_PAYLOAD_SIZE)



if __name__ == '__main__':
    unittest.main()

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
        from changedetectionio.jinja2_custom import safe_jinja as module
        seen = []

        def note(i):
            seen.append(i)
            return 'x' * 100

        with mock.patch.object(module, 'JINJA2_MAX_RETURN_PAYLOAD_SIZE', 1000):
            started = time.time()
            rendered = module.render('{% for i in seq %}{% for j in seq %}{{ note(j) }}{% endfor %}{% endfor %}',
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
        from changedetectionio.jinja2_custom import safe_jinja as module
        with mock.patch.object(module, 'JINJA2_MAX_RENDER_SECONDS', -1):
            with self.assertRaises(jinja2.exceptions.SecurityError):
                module.render('{% for i in seq %}x{% endfor %}', seq=[1, 2, 3])



if __name__ == '__main__':
    unittest.main()

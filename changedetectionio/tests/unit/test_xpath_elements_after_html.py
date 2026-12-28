"""Elements after </html> made every XPath filter fail with an AssertionError that has no message"""
import pytest

from changedetectionio import html_tools

# As on the real pages, the whitespace before the doctype makes no difference
PAGE = ('\r\n\r\n      <!doctype html>\r\n<html><head><title>t</title></head>'
        '<body><table class="staff"><tr><td>Some name</td></tr></table></body>\r\n</html>\r\n')

TRAILING = {
    'script': '<script>var after = 1;</script>',
    'div': '<div>after</div>',
    'several': '<div>after</div><p>more</p><script>1</script>',
    'comment': '<!-- after -->',
    'comment and element': '<!-- c --><div>after</div>',
    'text': 'after',
    'text and element': 'after<p>more</p>',
}


@pytest.mark.parametrize('trailing', TRAILING.values(), ids=TRAILING.keys())
def test_xpath_filter_works(trailing):
    xpath = "//table[contains(@class,'staff')]"
    result = html_tools.xpath_filter(xpath, PAGE + trailing)
    assert 'Some name' in result
    # The same as when the page had it inside the body
    assert result == html_tools.xpath_filter(xpath, PAGE.replace('</body>', trailing + '</body>'))


def test_trailing_content_is_at_the_end_of_the_body():
    content = PAGE + 'loose text<div>first</div>between<p>second</p>'
    assert 'first' in html_tools.xpath_filter('/html/body/div', content)
    assert 'second' in html_tools.xpath_filter('/html/body/*[last()]', content)

    body = html_tools.xpath_filter('/html/body', content)
    positions = [body.index(text) for text in ('Some name', 'loose text', 'first', 'between', 'second')]
    assert positions == sorted(positions)

    assert html_tools.xpath_filter('count(//html)', content) == '1'


def test_page_without_a_body_element():
    content = '<html><head></head><frameset><frame src="a"></frameset></html><p>after</p>'
    assert 'after' in html_tools.xpath_filter('//p', content)

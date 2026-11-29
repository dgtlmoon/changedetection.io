"""Click X,Y takes document coordinates, so it has to scroll them into the viewport.

The element map is scraped as bbox.top + scroll_y and the browser steps screenshot is
the whole document, while Playwright's mouse coordinates are viewport relative. Passing
the value straight to page.mouse.click() therefore lands one scroll offset away, which
is what made cookie banners unclickable (#4100).
"""
import asyncio
import unittest

from changedetectionio.browser_steps.browser_steps import steppable_browser_interface


class _FakeMouse:
    def __init__(self):
        self.clicks = []

    async def click(self, x, y, delay=0):
        self.clicks.append((x, y))


class _FakePage:
    """Scrolls like a browser on a tall page: window.scrollTo() clamps to the document."""

    def __init__(self, scroll_y=0, viewport_height=720, document_height=25000):
        self.scroll_y = scroll_y
        self.viewport_height = viewport_height
        self.document_height = document_height
        self.mouse = _FakeMouse()

    async def evaluate(self, script, arg=None):
        if 'window.scrollTo' in script:
            target = max(0, arg - self.viewport_height / 2)
            self.scroll_y = min(target, self.document_height - self.viewport_height)
        return self.scroll_y


def _stepper(page):
    stepper = object.__new__(steppable_browser_interface)
    stepper.page = page
    return stepper


class TestClickXY(unittest.TestCase):
    def test_point_far_down_the_page_is_scrolled_into_view_first(self):
        page = _FakePage(scroll_y=10000)
        asyncio.run(_stepper(page).action_click_x_y(None, '120,1200'))

        self.assertEqual(page.scroll_y, 840)
        self.assertEqual(page.mouse.clicks, [(120, 360)])

    def test_point_in_the_viewport_is_clicked_where_it_is(self):
        page = _FakePage(scroll_y=0)
        asyncio.run(_stepper(page).action_click_x_y(None, '120,300'))

        self.assertEqual(page.scroll_y, 0)
        self.assertEqual(page.mouse.clicks, [(120, 300)])

    def test_point_at_the_top_does_not_scroll_past_zero(self):
        page = _FakePage(scroll_y=4000)
        asyncio.run(_stepper(page).action_click_x_y(None, '50,20'))

        self.assertEqual(page.scroll_y, 0)
        self.assertEqual(page.mouse.clicks, [(50, 20)])

    def test_malformed_value_clicks_nothing(self):
        page = _FakePage()
        asyncio.run(_stepper(page).action_click_x_y(None, 'not coords'))

        self.assertEqual(page.mouse.clicks, [])


if __name__ == '__main__':
    unittest.main()

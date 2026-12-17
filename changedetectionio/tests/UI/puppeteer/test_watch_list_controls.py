from .browser import leave_page, run_in_browser, site_url, wait_until
from .test_group_chips import _add_watch


def test_closed_panels_skip_keyboard_focus(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        await page.setViewport({'width': 390, 'height': 844})
        await page.goto(site_url('watchlist.index'))
        await page.focus('#hamburger-toggle')
        await page.keyboard.press('Tab')
        assert await page.evaluate("() => document.activeElement.id === 'url'")
        await page.keyboard.down('Shift')
        await page.keyboard.press('Tab')
        await page.keyboard.up('Shift')
        assert await page.evaluate("() => document.activeElement.id === 'hamburger-toggle'")

        await page.keyboard.press('Enter')
        await page.keyboard.press('Tab')
        assert await page.evaluate("() => !!document.activeElement.closest('#mobile-menu-drawer')")
        await page.keyboard.press('Escape')
        assert await page.evaluate("() => document.activeElement.id === 'hamburger-toggle'")

    run_in_browser(steps, 'watch-list-keyboard')


def test_support_panel_keyboard(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        await page.goto(site_url('watchlist.index'))
        await page.focus('#heart-us button')
        await page.keyboard.press('Enter')
        assert await page.evaluate("() => document.activeElement.getAttribute('aria-expanded') === 'true'")
        await page.keyboard.press('Tab')
        assert await page.evaluate("() => !!document.activeElement.closest('#overlay')")
        await page.keyboard.press('Escape')
        assert await page.evaluate("() => document.activeElement.matches('#heart-us button')")
        assert await page.evaluate("() => document.activeElement.getAttribute('aria-expanded') === 'false'")
        await page.keyboard.press('Tab')
        assert await page.evaluate("() => document.activeElement.id === 'url'")

    run_in_browser(steps, 'watch-list-support')


async def _tap_control(page, selector):
    # A selector-based tap scrolls the target into view, hiding horizontal overflow.
    box = await (await page.querySelector(selector)).boundingBox()
    assert 0 <= box['x'] and box['x'] + box['width'] <= await page.evaluate('visualViewport.width')
    await page.touchscreen.tap(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)


def test_mobile_menu_fits_screen(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        await page.setViewport({'width': 320, 'height': 568, 'isMobile': True, 'hasTouch': True})
        await page.goto(site_url('watchlist.index'))
        await _tap_control(page, '#hamburger-toggle')
        await wait_until(page, "document.querySelector('#hamburger-toggle').getAttribute('aria-expanded') === 'true'",
                         'the drawer to open')

    run_in_browser(steps, 'watch-list-menu')


def test_mobile_edit_opens_watch(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        await _add_watch(page, 'mobile-edit')
        await page.setViewport({'width': 320, 'height': 568, 'isMobile': True, 'hasTouch': True})
        await page.goto(site_url('watchlist.index'))
        edit_url = await page.evaluate("""() => {
            const edit = document.querySelector('.edit-link');
            window.scrollBy(0, edit.getBoundingClientRect().top - innerHeight / 2);
            return edit.href;
        }""")
        await leave_page(page, lambda: _tap_control(page, '.edit-link'), 'tapping Edit')
        await page.waitForSelector('.edit-form input[name="title"]')
        assert page.url.split('#')[0] == edit_url.split('#')[0]

    run_in_browser(steps, 'watch-list-edit')

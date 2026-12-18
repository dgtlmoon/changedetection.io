from .browser import run_in_browser, site_url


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

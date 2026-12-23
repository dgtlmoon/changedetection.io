#!/usr/bin/env python3
"""The form above the watch list has two buttons, "Watch" and "Edit first, then watch". On a phone they are a line
of their own under the address, on the screen; on a wider screen they end the row of the fields."""

from .browser import VIEWPORT, click_and_wait_for_new_page, press_enter_and_wait_for_new_page, run_in_browser, screenshot, site_url

FORM = '#new-watch-form'
WATCH = '#add-watch-go'
EDIT_FIRST = '#add-watch-edit-first'

LAYOUT = f"""() => {{
    const box = (selector) => document.querySelector(selector).getBoundingClientRect();
    const watch = box('{WATCH}'), editFirst = box('{EDIT_FIRST}'), address = box('{FORM} input[name="url"]'), form = box('{FORM}');
    // How wide the screen is. Only the buttons are looked at: another test's group with a long name can make the
    // page itself wider than the screen
    const screen = document.documentElement.clientWidth;
    return {{
        shown: watch.width > 0 && editFirst.width > 0,
        onTheScreen: watch.left >= 0 && editFirst.right <= screen + 0.5,
        insideTheForm: watch.left >= form.left && editFirst.right <= form.right + 0.5,
        sideBySide: Math.abs(watch.top - editFirst.top) < 2 && watch.right <= editFirst.left,
        underTheAddress: watch.top >= address.bottom,
        onTheAddressLine: Math.abs(watch.bottom - address.bottom) < 3 && watch.left > address.right,
        tallEnoughForAFinger: Math.min(watch.height, editFirst.height) >= 30,
    }};
}}"""

# What the second button says, and what it is called
LABEL = f"""() => {{
    const button = document.querySelector('{EDIT_FIRST}');
    return [button.innerText.trim(), button.getAttribute('aria-label')];
}}"""


def test_edit_first_button_on_a_phone(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        await page.setViewport({'width': 390, 'height': 844, 'isMobile': True, 'hasTouch': True})
        await page.goto(site_url('watchlist.index', tag=''))
        await page.waitForSelector(EDIT_FIRST, visible=True)
        assert await page.evaluate(LAYOUT) == {
            'shown': True, 'onTheScreen': True, 'insideTheForm': True, 'sideBySide': True,
            'underTheAddress': True, 'onTheAddressLine': False, 'tallEnoughForAFinger': True,
        }
        # The short words, with the full ones for a screen reader
        assert await page.evaluate(LABEL) == ['Edit > Watch', 'Edit first, then watch']
        await screenshot(page, 'quick-add-edit-first-phone', '#add-watch-ui')

        # It opens the new watch's settings, which is added paused until they are saved
        await page.type(f'{FORM} input[name="url"]', 'https://example.com/?edit-first-on-a-phone')
        await click_and_wait_for_new_page(page, EDIT_FIRST)
        where = await page.evaluate("""() => window.location.pathname + window.location.search""")
        assert '/edit/' in where and 'unpause_on_save=1' in where, where
        assert 'edit-first-on-a-phone' in await page.evaluate("""() => document.querySelector('input[name="url"]').value""")

    run_in_browser(steps, 'quick-add-edit-first-phone')


def test_edit_first_button_on_a_wide_screen(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        await page.goto(site_url('watchlist.index', tag=''))
        await page.waitForSelector(EDIT_FIRST, visible=True)
        assert await page.evaluate(LAYOUT) == {
            'shown': True, 'onTheScreen': True, 'insideTheForm': True, 'sideBySide': True,
            'underTheAddress': False, 'onTheAddressLine': True, 'tallEnoughForAFinger': True,
        }
        assert await page.evaluate(LABEL) == ['Edit first, then watch', 'Edit first, then watch']
        await screenshot(page, 'quick-add-edit-first-wide', '#add-watch-ui')

        # Between a phone and a wide screen the buttons are in the row of the fields: the short words again
        await page.setViewport({'width': 800, 'height': 900})
        layout = await page.evaluate(LAYOUT)
        assert layout['onTheAddressLine'] and layout['onTheScreen'] and layout['insideTheForm'], layout
        assert (await page.evaluate(LABEL))[0] == 'Edit > Watch'
        await page.setViewport(VIEWPORT)

        # Enter in the address field is "Watch": back on the list, nothing to edit first
        await page.type(f'{FORM} input[name="url"]', 'https://example.com/?enter-is-watch')
        await press_enter_and_wait_for_new_page(page)
        assert '/edit/' not in await page.evaluate("""() => window.location.pathname""")

    run_in_browser(steps, 'quick-add-edit-first-wide')

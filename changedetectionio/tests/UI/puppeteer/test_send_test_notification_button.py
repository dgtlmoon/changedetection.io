#!/usr/bin/env python3
"""The "Send test notification" button is there whenever a test has somewhere to go, in a real browser.

notifications.js hides it while the list of notification URLs is empty. A watch with no URLs of its own still sends
to the system-wide ones, and the test does too, but the button was hidden there as well: the only way to try a
watch's notification with its real data was to paste the system-wide URLs into the watch."""

from .browser import click_and_wait_for_new_page, run_in_browser, screenshot, site_url, wait_until
from .test_group_chips import _add_watch

BUTTON = '#send-test-notification'
URLS = 'textarea.notification-urls'
SHOWN = f"getComputedStyle(document.querySelector('{BUTTON}')).display !== 'none'"


async def _shown(page):
    return await page.evaluate(f"() => {SHOWN}")


async def _set_urls(page, value):
    """Typed into the list of notification URLs, as notifications.js hears it"""
    await page.evaluate("""(selector, value) => {
        const box = document.querySelector(selector);
        box.value = value;
        box.dispatchEvent(new Event('input', {bubbles: true}));
    }""", URLS, value)


async def _save_system_urls(page, value):
    await page.goto(site_url('settings.notifications.apprise'))
    await page.waitForSelector(BUTTON)
    await _set_urls(page, value)
    await click_and_wait_for_new_page(page, '#save_button')


async def _open_notifications_of(page, edit_url):
    await page.goto(edit_url + '#notifications')
    await page.waitForSelector(URLS, visible=True)
    await wait_until(page, "window.jQuery && document.readyState === 'complete'", "the edit page")


def test_send_test_notification_button_with_system_wide_urls(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        edit_url = await _add_watch(page, 'send-test-button')

        # Nothing anywhere to send to: nothing to test
        await _open_notifications_of(page, edit_url)
        assert not await _shown(page)
        # The watch's own
        await _set_urls(page, 'json://localhost/')
        assert await _shown(page)
        await _set_urls(page, '')
        assert not await _shown(page)

        await _save_system_urls(page, 'json://localhost/')
        try:
            # None of its own, the test goes to the system-wide ones
            await _open_notifications_of(page, edit_url)
            assert await page.evaluate(f"() => document.querySelector('{URLS}').value.trim()") == ''
            assert await _shown(page), "An empty list still sends to the system-wide URLs, so it can be tested"
            await screenshot(page, 'send-test-notification-with-system-wide-urls', selector='#notification-field-group')
            await _set_urls(page, 'json://localhost/')
            assert await _shown(page)
            await _set_urls(page, '')
            assert await _shown(page)

            # The settings page itself only tests what is typed in its box
            await page.goto(site_url('settings.notifications.apprise'))
            await page.waitForSelector(BUTTON)
            assert await _shown(page)
            await _set_urls(page, '')
            assert not await _shown(page)
        finally:
            # The application is shared with the other tests here
            await _save_system_urls(page, '')

        await _open_notifications_of(page, edit_url)
        assert not await _shown(page)

    run_in_browser(steps, 'send-test-notification-button')

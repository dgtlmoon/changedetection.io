#!/usr/bin/env python3
"""A long notification body on the notification activity page is cut off at 200px with "Show all", in a real browser.

The body of a notification is shown whole under "What is sent". A long one (a big diff) pushed everything under it,
the attempts and their errors, far down the page."""

import json
import os
import time

from . import browser
from .browser import run_in_browser, screenshot, site_url, wait_until

BODY = '#nq-rendered-body'
SHOW_ALL = '[data-nq-show-all="nq-rendered-body"]'

HEIGHT = f"() => Math.round(document.querySelector('{BODY}').getBoundingClientRect().height)"
BUTTON = f"""() => {{
    const button = document.querySelector('{SHOW_ALL}');
    return {{shown: getComputedStyle(button).display !== 'none', label: button.innerText.trim(), expanded: button.getAttribute('aria-expanded')}};
}}"""


def _sent_notification(body, random_part):
    """A notification in the application's "sent" list, as the file queue keeps it. Returns its ID."""
    now = int(time.time())
    item_id = f"{time.time_ns()}-1-json-none-{random_part}"
    path = os.path.join(browser.APP_DATASTORE_PATH, 'notifications', 'sent', f"{item_id}.a1.t{now}.json")
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump({'notification_title': 'A change', 'notification_body': body, 'notification_urls': ['json://localhost/'],
                   'notification_format': 'text', 'tokens_rendered': True, 'attempts_log': [{'at': now, 'ok': True}]}, f)
    os.replace(path + '.tmp', path)
    return item_id


def test_long_notification_body_is_cut_off_until_show_all(client, live_server, measure_memory_usage, datastore_path, running_app):
    long_id = _sent_notification('\n'.join(f"(changed) line {n} of a long change" for n in range(200)), 'aaaa1111')
    short_id = _sent_notification("One line changed\n(into) another", 'bbbb2222')

    async def steps(page):
        await page.goto(site_url('settings.notifications.queue', id=long_id))
        await page.waitForSelector(BODY, visible=True)
        await wait_until(page, f"document.querySelector('{BODY}').classList.contains('nq-collapsed')", "the long body to be cut off")
        whole = await page.evaluate(f"() => document.querySelector('{BODY}').scrollHeight")
        assert whole > 1000, "The test's body is a long one"
        assert await page.evaluate(HEIGHT) == 200
        assert await page.evaluate(BUTTON) == {'shown': True, 'label': 'Show all', 'expanded': 'false'}
        await screenshot(page, 'notification-long-body-cut-off')

        # All of it, with no scrollbar of its own
        await page.click(SHOW_ALL)
        assert await page.evaluate(HEIGHT) >= whole
        assert await page.evaluate(BUTTON) == {'shown': True, 'label': 'Show less', 'expanded': 'true'}

        await page.click(SHOW_ALL)
        assert await page.evaluate(HEIGHT) == 200
        assert (await page.evaluate(BUTTON))['label'] == 'Show all'

        # A short one is as it was: whole, and nothing to press
        await page.goto(site_url('settings.notifications.queue', id=short_id))
        await page.waitForSelector(BODY, visible=True)
        assert await page.evaluate(HEIGHT) < 200
        assert not (await page.evaluate(BUTTON))['shown']
        assert not await page.evaluate(f"() => document.querySelector('{BODY}').classList.contains('nq-collapsed')")

    run_in_browser(steps, 'notification-long-body')

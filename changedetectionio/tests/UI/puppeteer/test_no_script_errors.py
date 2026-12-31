#!/usr/bin/env python3
"""The watch list and the edit page of a watch run without a script error, in a real browser.

A script of one tab of the edit page ran on every window resize, whichever tab was open, and failed on what
only exists once that tab is in use: an error in the console each time, on a page that looked fine."""

import asyncio

from .browser import VIEWPORT, run_in_browser, site_url, wait_until
from .test_group_chips import _add_watch

# Narrower, then back: a script that follows the window size runs both times
SIZES = [{'width': 900, 'height': 900}, VIEWPORT]


def test_watch_list_and_edit_page_have_no_script_errors(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        errors = []
        where = ['']
        # A script that threw, and anything a script or the browser put in the console as an error
        def thrown(event):
            details = event.get('exceptionDetails', {})
            exception = details.get('exception', {})
            text = (exception.get('description') or exception.get('value') or details.get('text') or '').splitlines()[0]
            errors.append(f"{where[0]}: {text} ({details.get('url', '').split('/')[-1].split('?')[0]}:{details.get('lineNumber', 0) + 1})")
        # (Read from the browser's own event: pyppeteer's 'pageerror' has no text for an error thrown in an event handler)
        page._client.on('Runtime.exceptionThrown', thrown)
        def console(event):
            if event.get('type') != 'error':
                return
            text = ' '.join(str(arg.get('value') or arg.get('description') or '') for arg in event.get('args', []))
            frame = (event.get('stackTrace', {}).get('callFrames') or [{}])[0]
            errors.append(f"{where[0]}: console.error: {text.splitlines()[0] if text else ''} ({frame.get('url', '').split('/')[-1].split('?')[0]}:{frame.get('lineNumber', 0) + 1})")
        page._client.on('Runtime.consoleAPICalled', console)

        async def resize():
            for size in SIZES:
                await page.setViewport(size)
                await asyncio.sleep(0.3)

        where[0] = 'adding a watch'
        edit_url = await _add_watch(page, 'no-script-errors')

        where[0] = 'watch list'
        await page.goto(site_url('watchlist.index', tag=''))
        await wait_until(page, "document.readyState === 'complete' && document.querySelector('tr[data-watch-uuid]')", "the watch list with the new watch")
        await resize()

        # A page that is asked to leave and then stays (a download link, "leave this page?" answered with no)
        # keeps its live connection: it was closed at the asking, and the page said it was offline from then on
        await wait_until(page, "window.getComputedStyle(document.querySelector('#realtime-conn-error')).display === 'none'", "the live connection of the watch list")
        await page.evaluate("() => { window.dispatchEvent(new Event('beforeunload')); }")
        await asyncio.sleep(1)
        assert await page.evaluate("() => window.getComputedStyle(document.querySelector('#realtime-conn-error')).display") == 'none', \
            "Still connected for live updates after a leave that did not happen"

        where[0] = 'edit page'
        await page.goto(edit_url)
        await wait_until(page, "document.readyState === 'complete' && document.querySelectorAll('.tabs a').length", "the edit page with its tabs")
        await resize()

        # Every tab of it: opened, and the window resized while it is the one shown
        tabs = await page.evaluate("() => [...document.querySelectorAll('.tabs li a[href^=\"#\"]')].filter((a) => a.offsetParent !== null).map((a) => a.getAttribute('href'))")
        assert len(tabs) > 3, f"The edit page has its tabs: {tabs}"
        for tab in tabs:
            where[0] = f'edit page, tab {tab}'
            await page.click(f'.tabs a[href="{tab}"]')
            await asyncio.sleep(0.3)
            await resize()

        assert not errors, "No script errors:\n" + "\n".join(errors)

    run_in_browser(steps, 'no-script-errors')

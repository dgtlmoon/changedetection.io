#!/usr/bin/env python3
"""The watch list on a phone: the menu button, the sort headings and the buttons of a watch are on the screen, where
a finger reaches them without moving the page sideways. Nothing goes to a second line while it fits."""

import math

from .browser import click_and_wait_for_new_page, leave_page, run_in_browser, site_url, wait_until
from .test_group_chips import _add_watch

# What sticks out of it is cut off
LIST = '.cdio-table-clip'
HEADINGS = '.watch-table thead th'
# How wide the screen is. Not the visual viewport: when something makes the page wider than the screen (a group with a
# long name, from another test), the emulated phone zooms out and that one is as wide as the page
SCREEN = 'document.documentElement.clientWidth'

SHOWN = """const shown = (selector) => [...document.querySelectorAll(selector)].filter((e) => e.getClientRects().length)
        .map((e) => e.getBoundingClientRect());"""
ON_ONE_LINE = f"""(selector) => {{
    {SHOWN}
    const middles = shown(selector).map((box) => (box.top + box.bottom) / 2);
    return Math.max(...middles) - Math.min(...middles) < 10;
}}"""
INSIDE = f"""(selector, around) => {{
    {SHOWN}
    const edges = around ? document.querySelector(around).getBoundingClientRect() : {{left: 0, right: {SCREEN}}};
    return shown(selector).every((box) => box.left >= edges.left - 0.5 && box.right <= edges.right + 0.5);
}}"""
ENDS_ITS_ROW = """(selector) => {
    const item = document.querySelector(selector), row = item.parentElement;
    const end = row.getBoundingClientRect().right - parseFloat(getComputedStyle(row).paddingRight);
    return Math.abs(end - item.getBoundingClientRect().right) < 1;
}"""
# The rows a watch's buttons are in: where each ends
BUTTON_ROWS = f"""(buttons) => {{
    {SHOWN}
    const rows = [];
    for (const box of shown(buttons)) {{
        const row = rows.find((known) => Math.abs(known.top - box.top) < 10);
        if (row) row.right = Math.max(row.right, box.right);
        else rows.push({{top: box.top, right: box.right}});
    }}
    return rows;
}}"""
# The width the list has to have for the headings side by side: up to the link that takes the free room, a gap, and
# from the heading after it to the end
HEADINGS_NEED = """() => {
    const box = (selector) => document.querySelector(selector).getBoundingClientRect();
    const row = box('.watch-table thead tr');
    const gap = parseFloat(getComputedStyle(document.querySelector('.watch-table thead tr')).columnGap);
    return box('#th-webpage a').right - row.left + gap + row.right - box('#h-lastchecked').left;
}"""
# ... and for the buttons of a watch in one row: the buttons and the card's padding
BUTTONS_NEED = f"""(buttons) => {{
    {SHOWN}
    const card = getComputedStyle(document.querySelector(buttons).closest('tr'));
    return Math.max(...shown(buttons).map((box) => box.right)) - Math.min(...shown(buttons).map((box) => box.left))
        + parseFloat(card.paddingLeft) + parseFloat(card.paddingRight);
}}"""


def _phone(width):
    return {'width': width, 'height': 740, 'isMobile': True, 'hasTouch': True}


def _buttons_of(edit_url):
    return f'tr[data-watch-uuid="{edit_url.rstrip("/").split("/")[-1]}"] td.buttons .cdio-btn'


async def _tap_control(page, selector, around=None):
    # A selector-based tap scrolls the target into view, hiding horizontal overflow.
    assert await page.evaluate(INSIDE, selector, around), f"{selector} is on the screen and not cut off"
    box = await (await page.querySelector(selector)).boundingBox()
    await page.touchscreen.tap(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)


async def _open_list(page, width, language=None, checked_once=None):
    await page.setViewport(_phone(width))
    await page.goto(site_url('watchlist.index', tag=''))
    if language:
        await page.evaluate("""(url) => fetch(url, {method: 'POST', body: new URLSearchParams(
            {csrf_token: document.querySelector('input[name="csrf_token"]').value})})""", site_url('set_language', locale=language))
        await page.goto(site_url('watchlist.index', tag=''))
    if checked_once:
        # No watch is checked here (nothing is fetched). The row of one that was checked once has this class, and a
        # third button with it: Preview
        await page.evaluate("""(buttons) => document.querySelector(buttons).closest('tr').classList.add('single-history')""", checked_once)


async def _narrow_to_the_padding(page, needed):
    """Makes the screen 9px too narrow for `needed` (a width of the list): what needs it has room left only in the
    padding at the edge of the list, 12px."""
    around = await page.evaluate(f"() => {SCREEN} - document.querySelector('{LIST}').getBoundingClientRect().width")
    await page.setViewport(_phone(round(needed - 9 + around)))


def test_mobile_menu_fits_screen(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        gaps = f"""() => {{
            const box = (selector) => document.querySelector(selector).getBoundingClientRect();
            return [box('#menu-mute button').left - box('#menu-pause button').right,
                    {SCREEN} - box('#hamburger-toggle').right,
                    box('#mobile-home').right + box('#top-right-menu').width];
        }}"""
        await _open_list(page, 480)
        gap, after, row = await page.evaluate(gaps)
        assert (round(gap), round(after)) == (18, 9), "With room: the items 1.1rem apart, the last 0.55rem from the edge"

        # As narrow as the row still fits (about 359px): the menu button is in the bar's padding, at the edge of the screen
        await page.setViewport(_phone(math.ceil(row)))
        gap, after, _ = await page.evaluate(gaps)
        assert round(gap) == 18 and 0 <= after < 1, "The items are as far apart while the row fits"

        await _open_list(page, 320)
        await _tap_control(page, '#hamburger-toggle')
        await wait_until(page, "document.querySelector('#hamburger-toggle').getAttribute('aria-expanded') === 'true'",
                         'the drawer to open')

    run_in_browser(steps, 'watch-list-menu')


def test_mobile_menu_fits_screen_with_a_long_word_in_it(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        # "Wstrzymane" for "Paused": the menu is 30px wider than in English
        await _open_list(page, 375, language='pl')
        assert await page.evaluate(INSIDE, '#hamburger-toggle', None), "The menu button is on the screen"

    run_in_browser(steps, 'watch-list-menu-polish')


def test_mobile_headings_and_buttons_on_one_line_while_they_fit(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        buttons = _buttons_of(await _add_watch(page, 'mobile-one-line'))
        # About 360px wide with the fonts of a Linux desktop: the headings need the padding at the end of their row
        await _open_list(page, 480, checked_once=buttons)
        await _narrow_to_the_padding(page, await page.evaluate(HEADINGS_NEED))
        assert await page.evaluate(ON_ONE_LINE, HEADINGS), "The sort headings are on one line"
        assert await page.evaluate(INSIDE, HEADINGS, LIST), "... and none is cut off"
        assert await page.evaluate(ON_ONE_LINE, buttons), "Recheck, Edit and Preview are in one row"

        # In German the three buttons are longer: about 360px wide again, now they are what needs the padding
        await _open_list(page, 480, language='de', checked_once=buttons)
        await _narrow_to_the_padding(page, await page.evaluate(BUTTONS_NEED, buttons))
        assert await page.evaluate(ON_ONE_LINE, buttons), "The three buttons are in one row"
        assert await page.evaluate(INSIDE, buttons, LIST), "... and none is cut off"

    run_in_browser(steps, 'watch-list-one-line')


def test_mobile_buttons_wrap_when_they_do_not_fit(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        buttons = _buttons_of(await _add_watch(page, 'mobile-wrap'))
        # In Russian the three buttons are wider than the card of a small phone
        await _open_list(page, 320, language='ru', checked_once=buttons)
        rows = await page.evaluate(BUTTON_ROWS, buttons)
        assert len(rows) > 1, "The three buttons are in more than one row"
        assert await page.evaluate(INSIDE, buttons, LIST), "... and none is cut off"
        assert max(row['right'] for row in rows) - min(row['right'] for row in rows) < 1, "Each row ends where the card does"

    run_in_browser(steps, 'watch-list-wrap')


def test_mobile_edit_opens_watch(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        # A watch in a group with a long name, which no line of its card has room for
        await page.goto(site_url('watchlist.index', tag=''))
        await page.type('#new-watch-form input[name="url"]', 'https://example.com/?mobile-edit')
        await page.type('#new-watch-form .tag-chips-field input.tag-chips', 'mobile' * 10)
        await page.keyboard.press('Enter')
        await click_and_wait_for_new_page(page, '#add-watch-go')

        await _open_list(page, 320)
        assert await page.evaluate(INSIDE, HEADINGS, LIST), "No sort heading is cut off"
        assert await page.evaluate(ENDS_ITS_ROW, '#h-lastchanged'), '"Changed" is at the end of its line, the first or a second'
        edit_url = await page.evaluate("""() => {
            const edit = document.querySelector('.edit-link');
            window.scrollBy(0, edit.getBoundingClientRect().top - innerHeight / 2);
            return edit.href;
        }""")
        await leave_page(page, lambda: _tap_control(page, '.edit-link', LIST), 'tapping Edit')
        await page.waitForSelector('.edit-form input[name="title"]')
        assert page.url.split('#')[0] == edit_url.split('#')[0]

    run_in_browser(steps, 'watch-list-edit')

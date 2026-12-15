#!/usr/bin/env python3
"""Several groups open on the watch list, in a real browser: the "+" of a group adds it, the radio buttons choose
between the watches in any of them and those in every one, and the list comes back to all of it without ?tag."""

from .browser import click_and_wait_for_new_page, leave_page, run_in_browser, screenshot, site_url
from .test_group_chips import _add_groups

LISTER = '#tag-lister'


async def _open_groups(page):
    return sorted(await page.evaluate("""(lister) => [...document.querySelectorAll(lister + ' a.button-tag.active')].map((a) => a.textContent.trim())""", LISTER))


async def _match(page):
    return await page.evaluate("""(lister) => {
        const radio = document.querySelector(lister + ' .tag-match input:checked');
        return radio ? radio.value : null;
    }""", LISTER)


async def _click_group(page, title):
    """The button of a group in the row of groups, by its name"""
    await page.evaluate("""(lister, title) => {
        [...document.querySelectorAll(lister + ' .tag-tab > a.button-tag:first-child')].find((a) => a.textContent.trim() === title).dataset.testClick = '1';
    }""", LISTER, title)
    await click_and_wait_for_new_page(page, f'{LISTER} a[data-test-click="1"]')


def test_several_groups_and_the_any_or_all_choice(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        await _add_groups(page, ['Several one', 'Several two'])
        try:
            await page.goto(site_url('watchlist.index') + '?tag=')
            assert await page.querySelector(f'{LISTER} .tag-add') is None, 'Nothing to add to while "All" is open'

            await _click_group(page, 'Several one')
            assert await _open_groups(page) == ['Several one']
            assert await _match(page) is None, "One group, no choice to make"

            # The "+" right after the other group
            await click_and_wait_for_new_page(page, f'{LISTER} a.tag-add[aria-label$="Several two"]')
            assert await _open_groups(page) == ['Several one', 'Several two']
            assert await _match(page) == 'any'
            await screenshot(page, 'group-tabs-several', LISTER)

            await leave_page(page, lambda: page.click(f'{LISTER} .tag-match input[value="all"]'), "choosing all of these groups")
            assert await _match(page) == 'all'
            assert 'tag_match=all' in await page.evaluate("() => window.location.search")

            # Remembered: the address of the list on its own
            await page.goto(site_url('watchlist.index'))
            assert await page.evaluate("() => window.location.search") == ''
            assert await _open_groups(page) == ['Several one', 'Several two']
            assert await _match(page) == 'all'
        finally:
            # The application is shared with the other tests here: "All", which forgets the groups
            await page.goto(site_url('watchlist.index') + '?tag=')
        assert await _open_groups(page) == ['All']

    run_in_browser(steps, 'group-tabs-several')

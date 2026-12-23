#!/usr/bin/env python3
"""A day of the time schedule whose duration goes past midnight says so, on that day, in a real browser."""

from .browser import click_and_wait_for_new_page, run_in_browser, screenshot, site_url

TIMEZONE = '[name="application-scheduler_timezone_default"]'


async def _set(page, day, enabled=True, start='22:00', hours='8', minutes='0'):
    """Fills in one day of the schedule the way a person does: every field says it was changed"""
    await page.evaluate("""(day, enabled, values) => {
        const row = document.querySelector('#schedule-' + day);
        const changed = (field) => field.dispatchEvent(new Event('change', {bubbles: true}));
        const checkbox = row.querySelector('input[type=checkbox]');
        checkbox.checked = enabled;
        changed(checkbox);
        for (const [selector, value] of Object.entries(values)) {
            const field = row.querySelector(selector);
            field.value = value;
            changed(field);
        }
    }""", day, enabled, {'input[type=time]': start, 'select[name$="-duration-hours"]': hours,
                         'select[name$="-duration-minutes"]': minutes})


async def _days_with_the_note(page):
    return await page.evaluate("""() => [...document.querySelectorAll('.day-schedule')]
        .filter((row) => row.querySelector('.runs-into-next-day').offsetParent !== null)
        .map((row) => row.id.replace('schedule-', ''))""")


async def _save_timezone(page, timezone):
    """The schedule is only offered once a time zone is saved"""
    await page.goto(site_url('settings.settings_page'))
    before = await page.evaluate("(selector) => document.querySelector(selector).value", TIMEZONE)
    await page.evaluate("(selector, value) => { document.querySelector(selector).value = value; }", TIMEZONE, timezone)
    await click_and_wait_for_new_page(page, '#save_button')
    return before


def test_day_that_runs_into_the_next_day_says_so(client, live_server, measure_memory_usage, datastore_path, running_app):
    async def steps(page):
        timezone_before = await _save_timezone(page, 'UTC')
        try:
            await page.goto(site_url('settings.settings_page') + '#general')
            await page.evaluate("""() => {
                const enabled = document.querySelector('#requests-time_schedule_limit-enabled');
                if (!enabled.checked) enabled.click();
            }""")
            assert await _days_with_the_note(page) == [], "Whole days, from 00:00 for 24 hours"

            await _set(page, 'monday', start='22:00', hours='8')
            await _set(page, 'tuesday', start='16:00', hours='8')
            await _set(page, 'wednesday', start='16:00', hours='8', minutes='1')
            await _set(page, 'thursday', enabled=False, start='22:00', hours='8')
            assert await _days_with_the_note(page) == ['monday', 'wednesday'], "Not for ending at midnight, or for a day that is off"
            await screenshot(page, 'schedule-next-day', '#schedule-day-limits-wrapper')

            # The buttons that fill in all days
            await page.evaluate("() => document.querySelector('.set-schedule[data-template=business-hours]').click()")
            assert await _days_with_the_note(page) == []
        finally:
            await _save_timezone(page, timezone_before)

    run_in_browser(steps, 'schedule-next-day')

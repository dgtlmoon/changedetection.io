#!/usr/bin/env python3

from flask import url_for
from .util import set_original_response, set_modified_response, live_server_setup, wait_for_all_checks, delete_all_watches
from ..forms import REQUIRE_ATLEAST_ONE_TIME_PART_WHEN_NOT_GLOBAL_DEFAULT, REQUIRE_ATLEAST_ONE_TIME_PART_MESSAGE_DEFAULT


def test_recheck_time_field_validation_global_settings(client, live_server, measure_memory_usage, datastore_path):
    """
    Tests that the global settings time field has atleast one value for week/day/hours/minute/seconds etc entered
    class globalSettingsRequestForm(Form):
        time_between_check = RequiredFormField(TimeBetweenCheckForm)
    """
    res = client.post(
        url_for("settings.settings_page"),
        data={
              "requests-time_between_check-weeks": '',
              "requests-time_between_check-days": '',
              "requests-time_between_check-hours": '',
              "requests-time_between_check-minutes": '',
              "requests-time_between_check-seconds": '',
              },
        follow_redirects=True
    )


    assert REQUIRE_ATLEAST_ONE_TIME_PART_MESSAGE_DEFAULT.encode('utf-8') in res.data
    delete_all_watches(client)


def test_recheck_time_field_validation_single_watch(client, live_server, measure_memory_usage, datastore_path):
    """
    Tests that the global settings time field has atleast one value for week/day/hours/minute/seconds etc entered
    class globalSettingsRequestForm(Form):
        time_between_check = RequiredFormField(TimeBetweenCheckForm)
    """
    test_url = url_for('test_endpoint', _external=True)

    # Add our URL to the import page
    uuid = client.application.config.get('DATASTORE').add_watch(url=test_url)
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)

    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid="first"),
        data={
            "url": test_url,
            'fetch_backend': "html_requests",
            "time_between_check_use_default": "",  # OFF
            "time_between_check-weeks": '',
            "time_between_check-days": '',
            "time_between_check-hours": '',
            "time_between_check-minutes": '',
            "time_between_check-seconds": '',
        },
        follow_redirects=True
    )


    assert REQUIRE_ATLEAST_ONE_TIME_PART_WHEN_NOT_GLOBAL_DEFAULT.encode('utf-8') in res.data

    # Now set some time
    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid="first"),
        data={
            "url": test_url,
            'fetch_backend': "html_requests",
            "time_between_check_use_default": "",  # OFF
            "time_between_check-weeks": '',
            "time_between_check-days": '',
            "time_between_check-hours": '',
            "time_between_check-minutes": '5',
            "time_between_check-seconds": '',
        },
        follow_redirects=True
    )

    assert b"Updated watch." in res.data
    assert REQUIRE_ATLEAST_ONE_TIME_PART_WHEN_NOT_GLOBAL_DEFAULT.encode('utf-8') not in res.data

    # Now set to use defaults
    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid="first"),
        data={
            "url": test_url,
            'fetch_backend': "html_requests",
            "time_between_check_use_default": "y",  # ON YES
            "time_between_check-weeks": '',
            "time_between_check-days": '',
            "time_between_check-hours": '',
            "time_between_check-minutes": '',
            "time_between_check-seconds": '',
        },
        follow_redirects=True
    )

    assert b"Updated watch." in res.data
    assert REQUIRE_ATLEAST_ONE_TIME_PART_WHEN_NOT_GLOBAL_DEFAULT.encode('utf-8') not in res.data
    delete_all_watches(client)

def test_checkbox_open_diff_in_new_tab(client, live_server, measure_memory_usage, datastore_path):
    
    set_original_response(datastore_path=datastore_path)

    # Add our URL to the import page
    res = client.post(
        url_for("imports.import_page"),
        data={"urls": url_for('test_endpoint', _external=True)},
        follow_redirects=True
    )

    assert b"1 Imported" in res.data
    wait_for_all_checks(client)

    # Make a change
    set_modified_response(datastore_path=datastore_path)

    # Test case 1 - checkbox is enabled in settings
    res = client.post(
        url_for("settings.settings_page"),
        data={"application-ui-open_diff_in_new_tab": "1"},
        follow_redirects=True
    )
    assert b'Settings updated' in res.data

    # Force recheck
    res = client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    assert b'Queued 1 watch for rechecking.' in res.data

    wait_for_all_checks(client)
    
    res = client.get(url_for("watchlist.index"))
    lines = res.data.decode().split("\n")

    # Find link to diff page
    target_line = None
    for line in lines:
        if '/diff' in line:
            target_line = line.strip()
            break

    assert target_line != None
    assert 'target=' in target_line

    # Test case 2 - checkbox is disabled in settings
    res = client.post(
        url_for("settings.settings_page"),
        data={"application-ui-open_diff_in_new_tab": ""},
        follow_redirects=True
    )
    assert b'Settings updated' in res.data

    # Force recheck
    res = client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    assert b'Queued 1 watch for rechecking.' in res.data

    wait_for_all_checks(client)
    
    res = client.get(url_for("watchlist.index"))
    lines = res.data.decode().split("\n")

    # Find link to diff page
    target_line = None
    for line in lines:
        if '/diff' in line:
            target_line = line.strip()
            break

    assert target_line != None
    assert 'target=' not in target_line

    # Cleanup everything
    delete_all_watches(client)

def test_page_title_listing_behaviour(client, live_server, measure_memory_usage, datastore_path):

    set_original_response(extra_title="custom html", datastore_path=datastore_path)

    # either the manually entered title/description or the page link should be visible
    res = client.post(
        url_for("settings.settings_page"),
        data={"application-ui-use_page_title_in_list": "",
              "requests-time_between_check-minutes": 180,
              'application-fetch_backend': "html_requests"},
        follow_redirects=True
    )
    assert b"Settings updated." in res.data


    # Add our URL to the import page
    res = client.post(
        url_for("imports.import_page"),
        data={"urls": url_for('test_endpoint', _external=True)},
        follow_redirects=True
    )

    assert b"1 Imported" in res.data
    wait_for_all_checks(client)

    # We see the URL only, no title/description was manually entered
    res = client.get(url_for("watchlist.index"))
    assert url_for('test_endpoint', _external=True).encode('utf-8') in res.data


    # Now 'my title' should override
    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid="first"),
        data={
        "url": url_for('test_endpoint', _external=True),
        "title": "my title",
        "fetch_backend": "html_requests",
        "time_between_check_use_default": "y"},
        follow_redirects=True
    )
    assert b"Updated watch." in res.data
    res = client.get(url_for("watchlist.index"))
    assert b"my title" in res.data

    # Now we enable page <title> and unset the override title/description
    res = client.post(
        url_for("settings.settings_page"),
        data={"application-ui-use_page_title_in_list": "y",
              "requests-time_between_check-minutes": 180,
              'application-fetch_backend': "html_requests"},
        follow_redirects=True
    )
    assert b"Settings updated." in res.data

    # Page title description override should take precedence
    res = client.get(url_for("watchlist.index"))
    assert b"my title" in res.data

    # Remove page title description override and it should fall back to title
    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid="first"),
        data={
        "url": url_for('test_endpoint', _external=True),
        "title": "",
        "fetch_backend": "html_requests",
        "time_between_check_use_default": "y"},
        follow_redirects=True
    )
    assert b"Updated watch." in res.data

    # No page title description, and 'use_page_title_in_list' is on, it should show the <title>
    res = client.get(url_for("watchlist.index"))
    assert b"head titlecustom html" in res.data
    delete_all_watches(client)


def test_ui_viewed_unread_flag(client, live_server, measure_memory_usage, datastore_path):

    import time

    set_original_response(datastore_path=datastore_path, extra_title="custom html")

    # Add our URL to the import page
    res = client.post(
        url_for("imports.import_page"),
        data={"urls": url_for('test_endpoint', _external=True)+"\r\n"+url_for('test_endpoint', _external=True)},
        follow_redirects=True
    )

    assert b"2 Imported" in res.data
    wait_for_all_checks(client)

    set_modified_response(datastore_path=datastore_path)
    res = client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    assert b'Queued 2 watches for rechecking.' in res.data
    wait_for_all_checks(client)
    res = client.get(url_for("watchlist.index"))
    # The Unread filter chip carries the count; the span has classes before the id, so match on the id+value.
    assert b'id="unread-tab-counter">2<' in res.data
    assert res.data.count(b'data-watch-uuid') == 2

    # one should now be viewed, but two in total still
    client.get(url_for("ui.ui_diff.diff_history_page", uuid="first"))
    res = client.get(url_for("watchlist.index"))
    assert b'id="unread-tab-counter">1<' in res.data
    assert res.data.count(b'data-watch-uuid') == 2

    # check ?unread=1 works
    res = client.get(url_for("watchlist.index")+"?unread=1")
    assert res.data.count(b'data-watch-uuid') == 1
    assert b'id="unread-tab-counter">1<' in res.data

    # Mark all viewed test again - with 0 unread the Unread filter chip is hidden entirely
    client.post(url_for("ui.mark_all_viewed"), follow_redirects=True)
    time.sleep(0.2)
    res = client.get(url_for("watchlist.index"))
    assert b'unread-tab-counter' not in res.data, "Unread filter chip should disappear when there are no unread changes"
    delete_all_watches(client)


def test_watchlist_healthy_filter(client, live_server, measure_memory_usage, datastore_path):
    """#4245 - the 'Healthy' chip is the inverse of 'With errors' and both only appear when there is a mix."""
    datastore = client.application.config.get('DATASTORE')
    ok_uuid = datastore.add_watch(url='https://example.com/ok', extras={'paused': True})
    err_uuid = datastore.add_watch(url='https://example.com/err', extras={'paused': True})

    # Nothing failing - 'Healthy' would just equal 'All', so no chip
    res = client.get(url_for("watchlist.index"))
    assert b'post-list-healthy' not in res.data
    assert b'post-list-with-errors' not in res.data

    datastore.data['watching'][err_uuid]['last_error'] = 'Something went wrong'
    res = client.get(url_for("watchlist.index"))
    assert b'id="healthy-tab-counter">1<' in res.data
    assert b'id="with-errors-tab-counter">1<' in res.data
    assert res.data.count(b'data-watch-uuid') == 2

    res = client.get(url_for("watchlist.index", healthy=1))
    assert res.data.count(b'data-watch-uuid') == 1
    assert ok_uuid.encode() in res.data
    assert err_uuid.encode() not in res.data

    res = client.get(url_for("watchlist.index", with_errors=1))
    assert res.data.count(b'data-watch-uuid') == 1
    assert err_uuid.encode() in res.data
    assert ok_uuid.encode() not in res.data

    # Every watch failing - no healthy watches left to offer
    datastore.data['watching'][ok_uuid]['last_error'] = 'Also broken'
    res = client.get(url_for("watchlist.index"))
    assert b'post-list-healthy' not in res.data
    assert b'post-list-with-errors' in res.data

    delete_all_watches(client)


def test_watch_edit_page_says_which_watch(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    test_url = url_for('test_endpoint', _external=True)
    uuid = datastore.add_watch(url=test_url, extras={'paused': True})
    watch = datastore.data['watching'][uuid]

    def heading():
        res = client.get(url_for("ui.ui_edit.edit_page", uuid=uuid))
        assert res.status_code == 200
        return res.data.split(b'<h2 class="edit-form-heading edit-form-heading-oneline"')[1].split(b'>', 1)[1].split(b'</h2>')[0]

    # No title of its own, the URL
    assert heading() == b'Edit watch: ' + test_url.encode()

    # Its own title, above the tabs, text and never markup
    watch['title'] = "Shops <b>&</b> more"
    assert heading() == b'Edit watch: Shops &lt;b&gt;&amp;&lt;/b&gt; more'

    delete_all_watches(client)


def test_pages_say_what_they_are_in_the_browser_title(client, live_server, measure_memory_usage, datastore_path):
    import re
    datastore = client.application.config.get('DATASTORE')
    tag_uuid = datastore.add_tag(title="Shops")
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True, 'title': 'My shop'})

    def title(url):
        res = client.get(url, follow_redirects=True)
        assert res.status_code == 200, url
        return re.search(r'<title>(.*?)</title>', res.data.decode()).group(1)

    # What the page is comes first (it is what is left of a title in a narrow browser tab), the app's name last
    for url, expected in (
            (url_for("watchlist.index"), ''),
            (url_for("watchlist.index", tag=tag_uuid), 'Group: Shops - '),
            (url_for("tags.tags_overview_page"), 'Groups - '),
            (url_for("tags.form_tag_edit", uuid=tag_uuid), 'Group: Shops - '),
            (url_for("ui.ui_edit.edit_page", uuid=uuid), 'My shop - Edit - '),
            (url_for("imports.import_page"), 'Import - '),
            (url_for("settings.settings_page"), 'Settings - '),
            (url_for("settings.notifications.apprise"), 'Settings - Notifications - '),
            (url_for("settings.llm.llm_settings_page"), 'Settings - AI / LLM / MCP - '),
            (url_for("settings.llm.mcp_settings_page"), 'Settings - AI / LLM / MCP - '),
            (url_for("backups.create"), 'Backups - '),
            (url_for("backups.restore.restore"), 'Backups - Restore - '),
            (url_for("ui.clear_all_history"), 'Clear Histories - '),
            (url_for("ui.ui_queue.queue_page"), 'Check queue - '),
    ):
        assert title(url) == expected + 'Change Detection', url

    datastore.data['settings']['application']['tags'].clear()
    delete_all_watches(client)


def test_page_title_in_list_is_the_watch_s_own_choice_then_the_system_s(client, live_server, measure_memory_usage, datastore_path):
    """A watch on Yes or No is shown that way whatever the system setting is, only one left on "Default" follows it"""
    datastore = client.application.config.get('DATASTORE')
    ui_settings = datastore.data['settings']['application']['ui']
    test_url = url_for('test_endpoint', _external=True)

    uuids = {}
    for own in (None, True, False):
        uuid = datastore.add_watch(url=test_url + f"?own={own}", extras={'paused': True})
        watch = datastore.data['watching'][uuid]
        watch['page_title'] = f"Page title of {own}"
        watch['use_page_title_in_list'] = own
        uuids[own] = uuid

    def shown(system):
        ui_settings['use_page_title_in_list'] = system
        html = client.get(url_for("watchlist.index")).data.decode()
        return {own: f"Page title of {own}" in html for own in uuids}

    assert shown(system=True) == {None: True, True: True, False: False}, "A watch on No is not shown with its page title"
    assert shown(system=False) == {None: False, True: True, False: False}

    # The same answer for the RSS feeds, both take it from Watch.list_label
    ui_settings['use_page_title_in_list'] = True
    watch = datastore.data['watching'][uuids[False]]
    assert watch.list_label == watch.get('url')
    assert datastore.data['watching'][uuids[None]].list_label == "Page title of None"

    # A title the user gave the watch is used either way, it is not the page's <title>
    watch['title'] = "My own title"
    assert watch.list_label == "My own title"
    assert "My own title" in client.get(url_for("watchlist.index")).data.decode()
    watch['title'] = None

    # The "Web page" column is sorted by what it shows, not by a page title that is not shown
    import re
    def order():
        html = client.get(url_for("watchlist.index", sort='label', order='desc')).data.decode()
        rows = re.findall(r'<tr[^>]*data-watch-uuid="([^"]+)"', html)
        return [own for uuid in rows for own, u in uuids.items() if u == uuid]

    ui_settings['use_page_title_in_list'] = False
    datastore.data['watching'][uuids[True]]['page_title'] = "A page title"
    datastore.data['watching'][uuids[False]]['page_title'] = "Zzz page title, not shown"
    # Shown as "A page title", "..?own=False", "..?own=None" - by the page titles it would be True, None, False
    assert order() == [True, False, None]
    for own in (True, False):
        datastore.data['watching'][uuids[own]]['page_title'] = f"Page title of {own}"

    # Chosen on the watch's edit page
    res = client.post(url_for("ui.ui_edit.edit_page", uuid=uuids[None]),
                      data={"url": test_url + "?own=None", "fetch_backend": "html_requests",
                            "time_between_check_use_default": "y", "use_page_title_in_list": "false"},
                      follow_redirects=True)
    assert b"Updated watch." in res.data
    assert datastore.data['watching'][uuids[None]]['use_page_title_in_list'] is False
    assert shown(system=True)[None] is False

    ui_settings['use_page_title_in_list'] = True
    delete_all_watches(client)


def test_watch_list_accessibility_basics(client, live_server, measure_memory_usage, datastore_path):
    """The watch list has a main landmark, column headers that say they are column headers, and a name for every
    checkbox and icon-only sort link, so a screen reader can find and announce them (#4075)."""
    from lxml import html

    datastore = client.application.config.get('DATASTORE')
    datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'title': 'My accessible watch', 'paused': True})

    res = client.get(url_for("watchlist.index"))
    assert res.status_code == 200
    page = html.fromstring(res.data.decode('utf-8'))

    assert len(page.xpath('//main | //*[@role="main"]')) == 1, "The page has exactly one main landmark"

    headers = page.xpath('//table[contains(@class, "watch-table")]/thead//th')
    assert headers, "The watch list has column headers"
    assert all(th.get('scope') == 'col' for th in headers), "Every column header has scope=col"

    checkboxes = page.xpath('//table[contains(@class, "watch-table")]//input[@type="checkbox"]')
    assert len(checkboxes) >= 2, "The select-all checkbox and one for the watch"
    for checkbox in checkboxes:
        assert (checkbox.get('aria-label') or '').strip(), f"Checkbox has a name: {html.tostring(checkbox)}"
    assert page.xpath('//input[@name="uuids"][@aria-label="My accessible watch"]'), "A row's checkbox is named after its watch"

    for link in page.xpath('//table[contains(@class, "watch-table")]/thead//a'):
        name = (link.get('aria-label') or '').strip() or ''.join(link.itertext()).strip()
        assert name, f"Sort link has a name: {html.tostring(link)}"

    delete_all_watches(client)


def test_bulk_clear_errors_clears_the_notification_error_too(client, live_server, measure_memory_usage, datastore_path):
    """"Clear errors" left "Notification error detected" on the watch"""
    datastore = live_server.app.config['DATASTORE']
    uuids = [datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True}) for _ in range(2)]
    for uuid in uuids:
        datastore.update_watch(uuid=uuid, update_obj={'last_error': 'Something went wrong',
                                                      'last_notification_error': 'Notification error detected'})

    res = client.post(url_for("ui.form_watch_list_checkbox_operations"),
                      data={"op": "clear-errors", "uuids": uuids[0]}, follow_redirects=True)
    assert b'1 watches errors cleared' in res.data
    cleared, other = (datastore.data['watching'][uuid] for uuid in uuids)
    assert not cleared.get('last_error') and not cleared.get('last_notification_error')
    # Only the ones that were ticked
    assert other.get('last_error') and other.get('last_notification_error')
    assert res.data.count(b'Notification error detected') == 1

    delete_all_watches(client)

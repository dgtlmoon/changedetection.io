#!/usr/bin/env python3

import re
import time
from flask import url_for
from .util import live_server_setup, wait_for_all_checks, extract_rss_token_from_UI, get_UUID_for_tag_name, extract_UUID_from_client, delete_all_watches
import os

from ..store import ChangeDetectionStore


# def test_setup(client, live_server, measure_memory_usage, datastore_path):
   #  live_server_setup(live_server) # Setup on conftest per function

def set_original_response(datastore_path):
    test_return_data = """<html>
       <body>
     Some initial text<br>
     <p id="only-this">Should be only this</p>
     <br>
     <p id="not-this">And never this</p>
     </body>
     </html>
    """

    with open(os.path.join(datastore_path, "endpoint-content.txt"), "w") as f:
        f.write(test_return_data)
    return None

def set_modified_response(datastore_path):
    test_return_data = """<html>
       <body>
     Some initial text<br>
     <p id="only-this">Should be REALLY only this</p>
     <br>
     <p id="not-this">And never this</p>
     </body>
     </html>
    """

    with open(os.path.join(datastore_path, "endpoint-content.txt"), "w") as f:
        f.write(test_return_data)
    return None

def test_setup_group_tag(client, live_server, measure_memory_usage, datastore_path):
    
    set_original_response(datastore_path=datastore_path)

    # Add a tag with some config, import a tag and it should roughly work
    res = client.post(
        url_for("tags.form_tag_add"),
        data={"name": "test-tag"},
        follow_redirects=True
    )
    assert b"Tag added" in res.data
    assert b"test-tag" in res.data

    res = client.post(
        url_for("tags.form_tag_edit_submit", uuid="first"),
        data={"name": "test-tag",
              "include_filters": '#only-this',
              "subtractive_selectors": '#not-this'},
        follow_redirects=True
    )
    assert b"Updated" in res.data
    tag_uuid = get_UUID_for_tag_name(client, name="test-tag")
    res = client.get(
        url_for("tags.form_tag_edit", uuid="first")
    )
    assert b"#only-this" in res.data
    assert b"#not-this" in res.data

    # Tag should be setup and ready, now add a watch

    test_url = url_for('test_endpoint', _external=True)
    res = client.post(
        url_for("imports.import_page"),
        data={"urls": test_url + "?first-imported=1 test-tag, extra-import-tag"},
        follow_redirects=True
    )
    assert b"1 Imported" in res.data

    res = client.get(url_for("watchlist.index"))
    assert b'import-tag' in res.data
    assert b'extra-import-tag' in res.data

    res = client.get(
        url_for("tags.tags_overview_page"),
        follow_redirects=True
    )
    assert b'import-tag' in res.data
    assert b'extra-import-tag' in res.data

    wait_for_all_checks(client)

    res = client.get(url_for("watchlist.index"))
    assert b'Warning, no filters were found' not in res.data

    res = client.get(
        url_for("ui.ui_preview.preview_page", uuid="first"),
        follow_redirects=True
    )
    assert b'Should be only this' in res.data
    assert b'And never this' not in res.data

    res = client.get(
        url_for("ui.ui_edit.edit_page", uuid="first"),
        follow_redirects=True
    )
    # 2307 the UI notice should appear in the placeholder
    assert b'WARNING: Watch has tag/groups set with special filters' in res.data

    # RSS Group tag filter
    # An extra one that should be excluded
    res = client.post(
        url_for("imports.import_page"),
        data={"urls": test_url + "?should-be-excluded=1 some-tag"},
        follow_redirects=True
    )
    assert b"1 Imported" in res.data
    wait_for_all_checks(client)
    set_modified_response(datastore_path=datastore_path)
    res = client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)
    rss_token = extract_rss_token_from_UI(client)
    res = client.get(
        url_for("rss.feed", token=rss_token, tag="extra-import-tag", _external=True),
        follow_redirects=True
    )
    assert b"should-be-excluded" not in res.data
    assert res.status_code == 200
    assert b"first-imported=1" in res.data
    delete_all_watches(client)

def test_tag_import_singular(client, live_server, measure_memory_usage, datastore_path):
    

    test_url = url_for('test_endpoint', _external=True)
    res = client.post(
        url_for("imports.import_page"),
        data={"urls": test_url + " test-tag, test-tag\r\n"+ test_url + "?x=1 test-tag, test-tag\r\n"},
        follow_redirects=True
    )
    assert b"2 Imported" in res.data

    res = client.get(
        url_for("tags.tags_overview_page"),
        follow_redirects=True
    )
    # Should be only 1 tag because they both had the same
    assert len(live_server.app.config['DATASTORE'].data['settings']['application'].get('tags')) ==1

    delete_all_watches(client)

def test_tag_add_in_ui(client, live_server, measure_memory_usage, datastore_path):
    
#
    res = client.post(
        url_for("tags.form_tag_add"),
        data={"name": "new-test-tag"},
        follow_redirects=True
    )
    assert b"Tag added" in res.data
    assert b"new-test-tag" in res.data

    res = client.post(url_for("tags.delete_all"), follow_redirects=True)
    assert b'All tags deleted' in res.data

    delete_all_watches(client)

def test_group_tag_notification(client, live_server, measure_memory_usage, datastore_path):
    delete_all_watches(client)

    set_original_response(datastore_path=datastore_path)

    test_url = url_for('test_endpoint', _external=True)
    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={"url": test_url, "tags": 'test-tag, other-tag'},
        follow_redirects=True
    )

    assert b"Watch added" in res.data

    notification_url = url_for('test_notification_endpoint', _external=True).replace('http', 'json')
    notification_form_data = {"notification_urls": notification_url,
                              "notification_title": "New GROUP TAG ChangeDetection.io Notification - {{watch_url}}",
                              "notification_body": "BASE URL: {{base_url}}\n"
                                                   "Watch URL: {{watch_url}}\n"
                                                   "Watch UUID: {{watch_uuid}}\n"
                                                   "Watch title: {{watch_title}}\n"
                                                   "Watch tag: {{watch_tag}}\n"
                                                   "Preview: {{preview_url}}\n"
                                                   "Diff URL: {{diff_url}}\n"
                                                   "Snapshot: {{current_snapshot}}\n"
                                                   "Diff: {{diff}}\n"
                                                   "Diff Added: {{diff_added}}\n"
                                                   "Diff Removed: {{diff_removed}}\n"
                                                   "Diff Full: {{diff_full}}\n"
                                                   "Diff as Patch: {{diff_patch}}\n"
                                                   ":-)",
                              "notification_screenshot": True,
                              "notification_format": 'text',
                              # A new group's notifications are not used until it is switched on
                              "notification_group_mode": "fallback",
                              "title": "test-tag"}

    res = client.post(
        url_for("tags.form_tag_edit_submit", uuid=get_UUID_for_tag_name(client, name="test-tag")),
        data=notification_form_data,
        follow_redirects=True
    )
    assert b"Updated" in res.data

    wait_for_all_checks(client)

    set_modified_response(datastore_path=datastore_path)
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    time.sleep(3)

    assert os.path.isfile(os.path.join(datastore_path, "notification.txt"))

    # Verify what was sent as a notification, this file should exist
    with open(os.path.join(datastore_path, "notification.txt"), "r") as f:
        notification_submission = f.read()
    os.unlink(os.path.join(datastore_path, "notification.txt"))

    # Did we see the URL that had a change, in the notification?
    # Diff was correctly executed
    assert test_url in notification_submission
    assert ':-)' in notification_submission
    assert "Diff Full: Some initial text" in notification_submission
    assert "New GROUP TAG ChangeDetection.io" in notification_submission
    assert "test-tag" in notification_submission
    assert "other-tag" in notification_submission

    #@todo Test that multiple notifications fired
    #@todo Test that each of multiple notifications with different settings
    delete_all_watches(client)

def test_group_notification_mode_senders(client, live_server, measure_memory_usage, datastore_path):
    """Which notifications a change sends, for each "Send this group's notifications" choice.
    The default choice has to give exactly what the watch > group > system lookup always gave."""
    from changedetectionio.notification import (
        USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH,
        default_notification_body,
        default_notification_title,
    )
    from changedetectionio.notification_service import _check_cascading_vars, notification_senders

    delete_all_watches(client)
    datastore = live_server.app.config['DATASTORE']
    app_settings = datastore.data['settings']['application']
    app_settings['notification_urls'] = []
    app_settings['notification_format'] = 'htmlcolor'

    test_url = url_for('test_endpoint', _external=True)
    watch_uuid = datastore.add_watch(url=test_url, tag='mode-tag')
    watch = datastore.data['watching'][watch_uuid]
    tag = app_settings['tags'][get_UUID_for_tag_name(client, name="mode-tag")]

    group_urls = [url_for('test_notification_endpoint', _external=True).replace('http', 'json') + '?from=group']
    watch_urls = [url_for('test_notification_endpoint', _external=True).replace('http', 'json') + '?from=watch']
    system_urls = [url_for('test_notification_endpoint', _external=True).replace('http', 'json') + '?from=system']
    tag.update({'notification_urls': group_urls, 'notification_title': 'Group title', 'notification_body': 'Group body',
                'notification_format': 'text'})

    def lookup_as_always():
        return [{k: _check_cascading_vars(datastore, k, watch)
                 for k in ('notification_urls', 'notification_title', 'notification_body', 'notification_format')}]

    group_on_its_own = {'notification_urls': group_urls, 'notification_title': 'Group title',
                        'notification_body': 'Group body', 'notification_format': 'text'}

    # "Don't use" is what a new group has: nothing of the group is used, not its URLs and not its title, body or
    # format either. Same for anything that is not a mode.
    assert tag['notification_group_mode'] == 'off'
    for mode in ('off', None, 'not-a-mode'):
        tag['notification_group_mode'] = mode
        assert notification_senders(datastore, watch) == [], "No URLs anywhere, the group's are not used"
        watch['notification_urls'] = watch_urls
        assert notification_senders(datastore, watch) == [{
            'notification_urls': watch_urls,
            'notification_title': default_notification_title,
            'notification_body': default_notification_body,
            'notification_format': 'htmlcolor'}], "The group's title, body and format do not get into the watch's notification"
        watch['notification_urls'] = []

    # "Only if the watch has none of its own": the watch > group > system lookup as it always was.
    # The watch is on "System default", so the system format is used, not the group's
    assert watch.get('notification_format') == USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH
    tag['notification_group_mode'] = 'fallback'
    assert notification_senders(datastore, watch) == lookup_as_always()
    assert notification_senders(datastore, watch) == [{'notification_urls': group_urls, 'notification_title': 'Group title',
                                                        'notification_body': 'Group body', 'notification_format': 'htmlcolor'}]

    # ..and the watch's own URLs are sent instead of the group's, still with the group's title and body
    watch['notification_urls'] = watch_urls
    assert notification_senders(datastore, watch) == lookup_as_always()
    assert notification_senders(datastore, watch) == [{'notification_urls': watch_urls, 'notification_title': 'Group title',
                                                        'notification_body': 'Group body', 'notification_format': 'htmlcolor'}]

    # "As well as the watch's own": the watch's, then the group's with everything set on the group
    tag['notification_group_mode'] = 'add'
    senders = notification_senders(datastore, watch)
    assert len(senders) == 2
    assert senders[0]['notification_urls'] == watch_urls
    assert senders[0]['notification_body'] == default_notification_body, "The group is not part of the watch's lookup any more"
    assert senders[1] == group_on_its_own

    # "Instead of the watch's own"
    tag['notification_group_mode'] = 'replace'
    assert notification_senders(datastore, watch) == [group_on_its_own]

    # Two groups that each send on their own: both are sent, each with its own settings (#3959)
    second_tag_uuid = datastore.add_tag(title='second-mode-tag')
    second_tag = app_settings['tags'][second_tag_uuid]
    second_group_urls = [url_for('test_notification_endpoint', _external=True).replace('http', 'json') + '?from=second-group']
    second_tag.update({'notification_urls': second_group_urls, 'notification_title': 'Second title', 'notification_body': 'Second body',
                       'notification_format': 'markdown', 'notification_group_mode': 'add'})
    watch['tags'].append(second_tag_uuid)
    tag['notification_group_mode'] = 'add'
    assert notification_senders(datastore, watch)[1:] == [
        group_on_its_own,
        {'notification_urls': second_group_urls, 'notification_title': 'Second title', 'notification_body': 'Second body',
         'notification_format': 'markdown'}]
    # ..and when one of them replaces the watch's own, both groups are still sent, only the watch's is left out
    second_tag['notification_group_mode'] = 'replace'
    assert [s['notification_urls'] for s in notification_senders(datastore, watch)] == [group_urls, second_group_urls]
    watch['tags'].remove(second_tag_uuid)
    tag['notification_group_mode'] = 'replace'

    # A muted group sends nothing, the watch's own carries on
    tag['notification_muted'] = True
    assert [s['notification_urls'] for s in notification_senders(datastore, watch)] == [watch_urls]
    tag['notification_muted'] = False

    # The system-wide URLs are only for when nothing else is sent
    watch['notification_urls'] = []
    app_settings['notification_urls'] = system_urls
    tag['notification_group_mode'] = 'add'
    assert notification_senders(datastore, watch) == [group_on_its_own]
    # The group leaves its format to the system
    tag['notification_format'] = USE_SYSTEM_DEFAULT_NOTIFICATION_FORMAT_FOR_WATCH
    assert notification_senders(datastore, watch)[0]['notification_format'] == 'htmlcolor'
    # No URLs on a group that sends on its own: nothing from it, the system-wide ones as always
    tag['notification_urls'] = []
    assert [s['notification_urls'] for s in notification_senders(datastore, watch)] == [system_urls]
    assert notification_senders(datastore, watch) == lookup_as_always()

    app_settings['notification_urls'] = []
    delete_all_watches(client)


def test_group_notification_mode_sends_in_group_format(client, live_server, measure_memory_usage, datastore_path):
    """End to end: by default a group's notification goes out in the system format (as always),
    set to send as well as the watch's own it goes out in the format chosen on the group."""
    delete_all_watches(client)
    set_original_response(datastore_path=datastore_path)

    test_url = url_for('test_endpoint', _external=True)
    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={"url": test_url, "tags": 'format-tag'},
        follow_redirects=True
    )
    assert b"Watch added" in res.data
    wait_for_all_checks(client)

    notification_file = os.path.join(datastore_path, "notification.txt")
    notification_url = url_for('test_notification_endpoint', _external=True).replace('http', 'json')
    tag_uuid = get_UUID_for_tag_name(client, name="format-tag")
    tag_form_data = {"notification_urls": notification_url,
                     "notification_title": "Group format",
                     "notification_body": "first line\nsecond line {{watch_url}}",
                     "notification_format": 'text',
                     "notification_group_mode": "fallback",
                     "title": "format-tag"}

    def save_group_and_change_page(form_data, set_response):
        res = client.post(url_for("tags.form_tag_edit_submit", uuid=tag_uuid), data=form_data, follow_redirects=True)
        assert b"Updated" in res.data
        set_response(datastore_path=datastore_path)
        client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
        wait_for_all_checks(client)
        time.sleep(3)
        assert os.path.isfile(notification_file)
        with open(notification_file, "r") as f:
            notification_submission = f.read()
        os.unlink(notification_file)
        assert test_url in notification_submission
        return notification_submission

    # The form was posted without the new field, like any group saved before it existed
    assert '<br' in save_group_and_change_page(tag_form_data, set_modified_response), \
        "By default the system format (HTML) is used, the line break became <br>"
    assert live_server.app.config['DATASTORE'].data['settings']['application']['tags'][tag_uuid]['notification_group_mode'] == 'fallback'

    tag_form_data['notification_group_mode'] = 'add'
    assert '<br' not in save_group_and_change_page(tag_form_data, set_original_response), \
        "Sent on its own the group's notification is plain text"

    res = client.get(url_for("tags.form_tag_edit", uuid=tag_uuid))
    assert b"As well as the watch" in res.data

    delete_all_watches(client)


def test_group_notification_mode_every_group_sends(client, live_server, measure_memory_usage, datastore_path):
    """End to end, a watch in two groups that each have their own notification (#3959): by default
    one notification is sent, as always. With both groups set to send as well as the watch's own,
    each group's notification arrives with that group's own body."""
    delete_all_watches(client)
    set_original_response(datastore_path=datastore_path)

    test_url = url_for('test_endpoint', _external=True)
    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={"url": test_url, "tags": 'first-group, second-group'},
        follow_redirects=True
    )
    assert b"Watch added" in res.data
    wait_for_all_checks(client)

    notification_url_endpoint = url_for('test_notification_endpoint', _external=True).replace('http', 'post')
    received = {name: os.path.join(datastore_path, f"{name}.txt") for name in ('first-group', 'second-group')}

    def save_groups(mode=None):
        for name in received:
            form_data = {"notification_urls": f"{notification_url_endpoint}?outputfilename={name}.txt",
                         "notification_title": f"Title of {name}",
                         "notification_body": f"Body of {name} for {{{{watch_url}}}}",
                         "notification_format": 'text',
                         "title": name}
            form_data['notification_group_mode'] = mode or 'fallback'
            res = client.post(url_for("tags.form_tag_edit_submit", uuid=get_UUID_for_tag_name(client, name=name)),
                              data=form_data, follow_redirects=True)
            assert b"Updated" in res.data

    def change_page_and_collect(set_response):
        set_response(datastore_path=datastore_path)
        client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
        wait_for_all_checks(client)
        time.sleep(3)
        bodies = {}
        for name, path in received.items():
            if os.path.isfile(path):
                with open(path, "r") as f:
                    bodies[name] = f.read()
                os.unlink(path)
        return bodies

    # As it has always been: one notification, from the first group that has one
    save_groups()
    assert len(change_page_and_collect(set_modified_response)) == 1

    # Both groups send on their own
    save_groups(mode='add')
    bodies = change_page_and_collect(set_original_response)
    assert set(bodies) == set(received)
    for name, body in bodies.items():
        assert f"Body of {name} for {test_url}" in body

    delete_all_watches(client)


def test_limit_tag_ui(client, live_server, measure_memory_usage, datastore_path):

    test_url = url_for('test_random_content_endpoint', _external=True)

    # A space can label the tag, only the first one will have a tag
    client.post(
        url_for("imports.import_page"),
        data={"urls": f"{test_url} test-tag\r\n{test_url}"},
        follow_redirects=True
    )
    tag_uuid = get_UUID_for_tag_name(client, name="test-tag")
    assert tag_uuid

    res = client.get(url_for("watchlist.index"))
    assert b'test-tag' in res.data
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    # Should be both unviewed
    res = client.get(url_for("watchlist.index"))
    assert res.data.count(b' unviewed ') == 2


    # Now we recheck only the tag
    client.post(url_for('ui.mark_all_viewed', tag=tag_uuid), follow_redirects=True)
    wait_for_all_checks(client)

    # Should be only 1 unviewed. "All" asked for: without it the list comes back to the group it was last filtered by
    res = client.get(url_for("watchlist.index", tag=""))
    assert res.data.count(b' unviewed ') == 1


    delete_all_watches(client)
    res = client.post(url_for("tags.delete_all"), follow_redirects=True)
    assert b'All tags deleted' in res.data

def test_clone_tag_on_import(client, live_server, measure_memory_usage, datastore_path):
    
    test_url = url_for('test_endpoint', _external=True)
    res = client.post(
        url_for("imports.import_page"),
        data={"urls": test_url + " test-tag, another-tag\r\n"},
        follow_redirects=True
    )

    assert b"1 Imported" in res.data

    res = client.get(url_for("watchlist.index"))
    assert b'test-tag' in res.data
    assert b'another-tag' in res.data

    watch_uuid = next(iter(live_server.app.config['DATASTORE'].data['watching']))
    res = client.post(url_for("ui.form_clone", uuid=watch_uuid), follow_redirects=True)

    assert b'Cloned' in res.data
    res = client.get(url_for("watchlist.index"))
    # 2 times plus the top link to tag, plus the groups the "Group" action's modal suggests, plus the ones the
    # group field of the form that adds a watch suggests
    assert res.data.count(b'test-tag') == 5
    assert res.data.count(b'another-tag') == 5
    delete_all_watches(client)

def test_clone_tag_on_quickwatchform_add(client, live_server, measure_memory_usage, datastore_path):
    

    test_url = url_for('test_endpoint', _external=True)

    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add"),
        data={"url": test_url, "tags": ' test-tag, another-tag      '},
        follow_redirects=True
    )

    assert b"Watch added" in res.data

    res = client.get(url_for("watchlist.index"))
    assert b'test-tag' in res.data
    assert b'another-tag' in res.data

    watch_uuid = next(iter(live_server.app.config['DATASTORE'].data['watching']))
    res = client.post(url_for("ui.form_clone", uuid=watch_uuid), follow_redirects=True)
    assert b'Cloned' in res.data

    res = client.get(url_for("watchlist.index"))
    # 2 times plus the top link to tag, plus the groups the "Group" action's modal suggests, plus the ones the
    # group field of the form that adds a watch suggests
    assert res.data.count(b'test-tag') == 5
    assert res.data.count(b'another-tag') == 5
    delete_all_watches(client)

    res = client.post(url_for("tags.delete_all"), follow_redirects=True)
    assert b'All tags deleted' in res.data

def test_order_of_filters_tag_filter_and_watch_filter(client, live_server, measure_memory_usage, datastore_path):

    # Add a tag with some config, import a tag and it should roughly work
    res = client.post(
        url_for("tags.form_tag_add"),
        data={"name": "test-tag-keep-order"},
        follow_redirects=True
    )
    assert b"Tag added" in res.data
    assert b"test-tag-keep-order" in res.data
    tag_filters = [
            '#only-this', # duplicated filters
            '#only-this',
            '#only-this',
            '#only-this',
            ]

    res = client.post(
        url_for("tags.form_tag_edit_submit", uuid="first"),
        data={"name": "test-tag-keep-order",
              "include_filters": '\n'.join(tag_filters) },
        follow_redirects=True
    )
    assert b"Updated" in res.data
    tag_uuid = get_UUID_for_tag_name(client, name="test-tag-keep-order")
    res = client.get(
        url_for("tags.form_tag_edit", uuid="first")
    )
    assert b"#only-this" in res.data


    d = """<html>
       <body>
     Some initial text<br>
     <p id="only-this">And 1 this</p>
     <br>
     <p id="not-this">And 2 this</p>
     <p id="">And 3 this</p><!--/html/body/p[3]/-->
     <p id="">And 4 this</p><!--/html/body/p[4]/-->
     <p id="">And 5 this</p><!--/html/body/p[5]/-->
     <p id="">And 6 this</p><!--/html/body/p[6]/-->
     <p id="">And 7 this</p><!--/html/body/p[7]/-->
     <p id="">And 8 this</p><!--/html/body/p[8]/-->
     <p id="">And 9 this</p><!--/html/body/p[9]/-->
     <p id="">And 10 this</p><!--/html/body/p[10]/-->
     <p id="">And 11 this</p><!--/html/body/p[11]/-->
     <p id="">And 12 this</p><!--/html/body/p[12]/-->
     <p id="">And 13 this</p><!--/html/body/p[13]/-->
     <p id="">And 14 this</p><!--/html/body/p[14]/-->
     <p id="not-this">And 15 this</p><!--/html/body/p[15]/-->
     </body>
     </html>
    """

    with open(os.path.join(datastore_path, "endpoint-content.txt"), "w") as f:
        f.write(d)

    test_url = url_for('test_endpoint', _external=True)
    uuid = client.application.config.get('DATASTORE').add_watch(url=test_url)
    client.post(url_for("ui.form_watch_checknow"), follow_redirects=True)
    wait_for_all_checks(client)

    filters = [
            '/html/body/p[3]',
            '/html/body/p[4]',
            '/html/body/p[5]',
            '/html/body/p[6]',
            '/html/body/p[7]',
            '/html/body/p[8]',
            '/html/body/p[9]',
            '/html/body/p[10]',
            '/html/body/p[11]',
            '/html/body/p[12]',
            '/html/body/p[13]', # duplicated tags
            '/html/body/p[13]',
            '/html/body/p[13]',
            '/html/body/p[13]',
            '/html/body/p[13]',
            '/html/body/p[14]',
            ]

    res = client.post(
        url_for("ui.ui_edit.edit_page", uuid="first"),
        data={"include_filters": '\n'.join(filters),
            "url": test_url,
            "tags": "test-tag-keep-order",
            "headers": "",
            'fetch_backend': "html_requests",
            "time_between_check_use_default": "y"},
        follow_redirects=True
    )
    assert b"Updated watch." in res.data
    wait_for_all_checks(client)

    res = client.get(
        url_for("ui.ui_preview.preview_page", uuid="first"),
        follow_redirects=True
    )

    assert b"And 1 this" in res.data  # test-tag-keep-order

    a_tag_filter_check = b'And 1 this' #'#only-this' of tag_filters
    # check there is no duplication of tag_filters
    assert res.data.count(a_tag_filter_check) == 1, f"duplicated filters didn't removed {res.data.count(a_tag_filter_check)} of {a_tag_filter_check} in {res.data=}"

    a_filter_check = b"And 13 this" # '/html/body/p[13]'
    # check there is no duplication of filters
    assert res.data.count(a_filter_check) == 1, f"duplicated filters didn't removed. {res.data.count(a_filter_check)} of {a_filter_check} in {res.data=}"

    a_filter_check_not_include = b"And 2 this" # '/html/body/p[2]'
    assert a_filter_check_not_include not in res.data

    checklist = [
            b"And 3 this",
            b"And 4 this",
            b"And 5 this",
            b"And 6 this",
            b"And 7 this",
            b"And 8 this",
            b"And 9 this",
            b"And 10 this",
            b"And 11 this",
            b"And 12 this",
            b"And 13 this",
            b"And 14 this",
            b"And 1 this", # result of filter from tag.
            ]
    # check whether everything a user requested is there
    for test in checklist:
        assert test in res.data

    # check whether everything a user requested is in order of filters.
    n = 0
    for test in checklist:
        t_index = res.data[n:].find(test)
        # if the text is not searched, return -1.
        assert t_index >= 0, f"""failed because {test=} not in {res.data[n:]=}
#####################
Looks like some feature changed the order of result of filters.
#####################
the {test} appeared before. {test in res.data[:n]=}
{res.data[:n]=}
        """
        n += t_index + len(test)

    delete_all_watches(client)


def test_tag_json_persistence(client, live_server, measure_memory_usage, datastore_path):
    """
    Test that tags are saved to individual tag.json files and loaded correctly.

    This test verifies the update_27 tag storage refactoring:
    - Tags are saved to {uuid}/tag.json files
    - Tags persist across datastore restarts
    - Tag edits write to tag.json
    - Tag deletion removes tag.json file
    """
    import json

    datastore = client.application.config.get('DATASTORE')

    # 1. Create a tag
    res = client.post(
        url_for("tags.form_tag_add"),
        data={"name": "persistence-test-tag"},
        follow_redirects=True
    )
    assert b"Tag added" in res.data

    tag_uuid = get_UUID_for_tag_name(client, name="persistence-test-tag")
    assert tag_uuid, "Tag UUID should exist"

    # 2. Verify tag.json file was created
    tag_json_path = os.path.join(datastore_path, tag_uuid, "tag.json")
    assert os.path.exists(tag_json_path), f"tag.json should exist at {tag_json_path}"

    # 3. Verify tag.json contains correct data
    with open(tag_json_path, 'r') as f:
        tag_data = json.load(f)
    assert tag_data['title'] == 'persistence-test-tag'
    assert tag_data['uuid'] == tag_uuid
    assert 'date_created' in tag_data

    # 4. Edit the tag
    res = client.post(
        url_for("tags.form_tag_edit_submit", uuid=tag_uuid),
        data={
            "name": "persistence-test-tag",
            "notification_muted": True,
            "include_filters": '#test-filter'
        },
        follow_redirects=True
    )
    assert b"Updated" in res.data

    # 5. Verify tag.json was updated
    with open(tag_json_path, 'r') as f:
        tag_data = json.load(f)
    assert tag_data['notification_muted'] == True
    assert '#test-filter' in tag_data.get('include_filters', [])

    # 5a. Verify tag is NOT in changedetection.json (tags should be in tag.json only)
    changedetection_json_path = os.path.join(datastore_path, "changedetection.json")
    with open(changedetection_json_path, 'r') as f:
        settings_data = json.load(f)
    # Tags dict should be empty in settings (all tags are in individual files)
    assert settings_data['settings']['application']['tags'] == {}, \
        "Tags should NOT be saved to changedetection.json (should be empty dict)"

    # 6. Simulate restart - reload datastore
    datastore2 = ChangeDetectionStore(datastore_path=datastore_path, include_default_watches=False, version_tag='test')

    # 7. Verify tag was loaded from tag.json
    assert tag_uuid in datastore2.data['settings']['application']['tags']
    loaded_tag = datastore2.data['settings']['application']['tags'][tag_uuid]
    assert loaded_tag['title'] == 'persistence-test-tag'
    assert loaded_tag['notification_muted'] == True
    assert '#test-filter' in loaded_tag.get('include_filters', [])

    # 8. Delete the tag via API
    res = client.post(url_for("tags.delete", uuid=tag_uuid), follow_redirects=True)
    assert b"Tag deleted" in res.data

    # 9. Verify tag.json file was deleted
    assert not os.path.exists(tag_json_path), f"tag.json should be deleted at {tag_json_path}"

    # 10. Verify tag is removed from settings
    assert tag_uuid not in datastore.data['settings']['application']['tags']

    delete_all_watches(client)


def test_tag_json_migration_update_27(client, live_server, measure_memory_usage, datastore_path):
    """
    Test that update_27 migration correctly moves tags to individual files.

    This simulates a pre-update_27 datastore and verifies migration works.
    """
    import json

    # 1. Create multiple tags
    tag_names = ['migration-tag-1', 'migration-tag-2', 'migration-tag-3']
    tag_uuids = []

    for tag_name in tag_names:
        res = client.post(
            url_for("tags.form_tag_add"),
            data={"name": tag_name},
            follow_redirects=True
        )
        assert b"Tag added" in res.data
        tag_uuid = get_UUID_for_tag_name(client, name=tag_name)
        tag_uuids.append(tag_uuid)

    # 2. Verify all tag.json files exist (update_27 already ran during add_tag)
    for tag_uuid in tag_uuids:
        tag_json_path = os.path.join(datastore_path, tag_uuid, "tag.json")
        assert os.path.exists(tag_json_path), f"tag.json should exist for {tag_uuid}"

    # 2a. Verify tags are NOT in changedetection.json
    changedetection_json_path = os.path.join(datastore_path, "changedetection.json")
    with open(changedetection_json_path, 'r') as f:
        settings_data = json.load(f)
    assert settings_data['settings']['application']['tags'] == {}, \
        "Tags should NOT be in changedetection.json after migration"

    # 3. Simulate restart
    datastore2 = ChangeDetectionStore(datastore_path=datastore_path, include_default_watches=False, version_tag='test')

    # 4. Verify all tags loaded from tag.json files
    for idx, tag_uuid in enumerate(tag_uuids):
        assert tag_uuid in datastore2.data['settings']['application']['tags']
        loaded_tag = datastore2.data['settings']['application']['tags'][tag_uuid]
        assert loaded_tag['title'] == tag_names[idx]

    # Cleanup
    res = client.post(url_for("tags.delete_all"), follow_redirects=True)
    assert b'All tags deleted' in res.data

    # Verify all tag.json files were deleted
    for tag_uuid in tag_uuids:
        tag_json_path = os.path.join(datastore_path, tag_uuid, "tag.json")
        assert not os.path.exists(tag_json_path), f"tag.json should be deleted for {tag_uuid}"

    delete_all_watches(client)


def test_add_watch_from_inside_group(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    """Adding a watch while a group is open on the watch list puts it in that group (#4749)"""
    from changedetectionio.blueprint.add_watch_ui import browser_config
    # The sidebar "Add a page watch" link is only offered with a browser that can render a live preview
    monkeypatch.setattr(browser_config, 'list_visual_browser_choices',
                        lambda datastore: [('html_webdriver', 'WebDriver Chrome/Javascript')])

    datastore = live_server.app.config['DATASTORE']
    tag_uuid = datastore.add_tag('Shopping list')
    test_url = url_for('test_endpoint', _external=True)

    # Outside a group, nothing is preselected: the quick-add form has its group field, empty
    res = client.get(url_for("watchlist.index"))
    quick_add = re.search(rb'<form[^>]*id="new-watch-form".*?</form>', res.data, re.S).group(0)
    field = re.search(rb'<input[^>]*name="tags"[^>]*>', quick_add).group(0)
    assert b'type="text"' in field and b'tag-chips' in field and b'value=""' in field
    assert f'href="{url_for("add_watch_ui.add_watch_ui_index")}"'.encode() in res.data
    # (the field itself: every group is also listed next to it, for its suggestions)
    res = client.get(url_for("add_watch_ui.add_watch_ui_index"))
    assert b'value="Shopping list"' not in re.search(rb'<input[^>]*name="tags"[^>]*>', res.data).group(0)

    res = client.get(url_for("watchlist.index", tag=tag_uuid))
    # The quick-add form starts with the open group in its group field, and returns to it afterwards
    quick_add = re.search(rb'<form[^>]*id="new-watch-form".*?</form>', res.data, re.S).group(0)
    assert b'value="Shopping list"' in re.search(rb'<input[^>]*name="tags"[^>]*>', quick_add).group(0)
    assert url_for("ui.ui_views.form_quick_watch_add", tag=tag_uuid).encode() in res.data
    # The sidebar "Add a page watch" link takes the open group along
    add_watch_ui_url = url_for("add_watch_ui.add_watch_ui_index", tag=tag_uuid)
    assert f'href="{add_watch_ui_url}"'.encode() in res.data

    # and the Add-Watch page starts with that group filled in
    res = client.get(add_watch_ui_url)
    assert b'value="Shopping list"' in re.search(rb'<input[^>]*name="tags"[^>]*>', res.data).group(0)

    # Same as submitting the quick-add form from inside the group
    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add", tag=tag_uuid),
        data={"url": test_url, "tags": tag_uuid},
    )
    assert res.status_code == 302
    assert res.location.endswith(url_for("watchlist.index", tag=tag_uuid))

    watch = next(iter(datastore.data['watching'].values()))
    assert watch['tags'] == [tag_uuid]
    # No duplicate group was created from the UUID
    assert len(datastore.data['settings']['application']['tags']) == 1

    # As the form sends it now: the names in its group field, the open group and one that is new
    res = client.post(
        url_for("ui.ui_views.form_quick_watch_add", tag=tag_uuid),
        data={"url": test_url + "?second", "tags": "Shopping list, Wishes"},
    )
    assert res.status_code == 302
    tags = datastore.data['settings']['application']['tags']
    wishes = next(uuid for uuid, tag in tags.items() if tag['title'] == 'Wishes')
    second = next(w for w in datastore.data['watching'].values() if w['url'].endswith('?second'))
    # (a watch's groups are not kept in the order they were given)
    assert sorted(second['tags']) == sorted([tag_uuid, wishes])
    assert len(tags) == 2, "The open group was not made a second time"

    delete_all_watches(client)


def test_group_edit_page_says_which_group(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    tag_uuid = datastore.add_tag(title="Shops <b>&</b> more")
    title = datastore.data['settings']['application']['tags'][tag_uuid]['title']

    res = client.get(url_for("tags.form_tag_edit", uuid=tag_uuid))
    assert res.status_code == 200
    escaped = title.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').encode()
    # Above the tabs and in the browser tab's title, the name is text and never markup
    assert b'<h2 class="edit-form-heading">Group: ' + escaped + b'</h2>' in res.data
    assert b'<title>Change Detection - Group: ' + escaped + b'</title>' in res.data
    assert b'<b>&</b> more' not in res.data

    # And the list of groups
    assert b'<title>Change Detection - Groups</title>' in client.get(url_for("tags.tags_overview_page")).data

    datastore.data['settings']['application']['tags'].clear()


def test_group_notification_dont_use_and_the_update_for_older_groups(client, live_server, measure_memory_usage, datastore_path):
    """A new group starts on "Don't use". Groups from before that choice existed go on notifying as they did:
    update_36 gives each the mode it effectively had (and so does restoring one from an older backup)."""
    from changedetectionio.notification import group_notification_mode_for_older_data

    delete_all_watches(client)
    datastore = live_server.app.config['DATASTORE']
    tags = datastore.data['settings']['application']['tags']
    tags.clear()
    urls = [url_for('test_notification_endpoint', _external=True).replace('http', 'json')]

    # The form: "Don't use" is offered first, and is what a new group has
    new_uuid = datastore.add_tag(title='brand new')
    assert tags[new_uuid]['notification_group_mode'] == 'off'
    res = client.get(url_for("tags.form_tag_edit", uuid=new_uuid))
    page = res.data.decode()
    assert page.index('name="notification_group_mode" type="radio" value="off"') < page.index('name="notification_group_mode" type="radio" value="fallback"')
    assert 'checked id="notification_group_mode-0" name="notification_group_mode" type="radio" value="off"' in page

    # Groups as older versions left them: no mode stored at all, or the 'fallback' every group was saved with
    def older(title, **settings):
        uuid = datastore.add_tag(title=title)
        tags[uuid].update(settings)
        if 'notification_group_mode' not in settings:
            # As it comes off the disk of an older version: the model fills in the default
            tags[uuid]['notification_group_mode'] = 'off'
        return uuid

    with_urls_never_saved = older('urls, never had the setting', notification_urls=urls)
    with_urls_fallback = older('urls, saved as fallback', notification_urls=urls, notification_group_mode='fallback')
    with_urls_add = older('urls, add', notification_urls=urls, notification_group_mode='add')
    with_urls_replace = older('urls, replace', notification_urls=urls, notification_group_mode='replace')
    only_a_format = older('no urls, only a format', notification_format='text', notification_body='Group body',
                          notification_group_mode='fallback')
    nothing = older('nothing set')

    datastore.update_36()

    assert tags[with_urls_never_saved]['notification_group_mode'] == 'fallback', "Was notifying, goes on notifying"
    assert tags[with_urls_fallback]['notification_group_mode'] == 'fallback'
    assert tags[with_urls_add]['notification_group_mode'] == 'add'
    assert tags[with_urls_replace]['notification_group_mode'] == 'replace'
    assert tags[only_a_format]['notification_group_mode'] == 'off', "Could not send anything, only bled its format into its watches"
    assert tags[nothing]['notification_group_mode'] == 'off'
    assert tags[new_uuid]['notification_group_mode'] == 'off'

    # Stored, not only in memory
    import json
    with open(os.path.join(datastore_path, with_urls_never_saved, 'tag.json')) as f:
        assert json.load(f)['notification_group_mode'] == 'fallback'

    # What a restore does for a group of an older backup, which has no mode in its tag.json
    assert group_notification_mode_for_older_data({'notification_urls': urls}) == 'fallback'
    assert group_notification_mode_for_older_data({'notification_format': 'text'}) == 'off'
    assert group_notification_mode_for_older_data({}) == 'off'

    tags.clear()


def test_delete_group_says_its_watches_are_kept(client, live_server, measure_memory_usage, datastore_path):
    """Deleting a group takes the group away, not the watches in it. The question that is asked says so.

    That question is put into the dialog as HTML. The group's name in it was not escaped for that: a group called
    <img src=x onerror=...> had its script run when Delete (or Unlink) was clicked.
    """
    import html
    import time
    datastore = live_server.app.config['DATASTORE']
    name = '<img src=x onerror="alert(1)"> & co'
    tag_uuid = datastore.add_tag(name)
    watch_uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True}, tag_uuids=[tag_uuid])

    page = client.get(url_for("tags.tags_overview_page")).get_data(as_text=True)

    def question(title):
        # What the browser reads out of the attribute, which modal.js then uses as HTML
        return html.unescape(re.search(r'data-confirm-title="%s"\s+data-confirm-message="([^"]*)"' % re.escape(title), page).group(1))

    asked = question('Delete Group?')
    assert 'This action cannot be undone.' in asked
    assert 'Only the group is deleted, its watches are kept.' in asked
    for asked in (asked, question('Unlink Group?')):
        assert '<img' not in asked, "The name is not markup in the dialog"
        shown = re.search(r'<strong>(.*?)</strong>', asked).group(1)
        assert '<' not in shown and html.unescape(shown) == name, "It is shown as the text it is"

    # And the watches are kept
    client.post(url_for("tags.delete", uuid=tag_uuid), follow_redirects=True)
    for _ in range(50):
        if not datastore.data['watching'][watch_uuid]['tags']:
            break
        time.sleep(0.1)
    assert tag_uuid not in datastore.data['settings']['application']['tags']
    assert watch_uuid in datastore.data['watching'] and datastore.data['watching'][watch_uuid]['tags'] == []

    delete_all_watches(client)


def test_group_edit_refuses_what_is_not_valid(client, live_server, measure_memory_usage, datastore_path):
    """The group's page validates what it is sent, an invalid value is refused and nothing of that save is kept"""
    datastore = client.application.config.get('DATASTORE')
    tag_uuid = datastore.add_tag(title="Shops")
    tag = datastore.data['settings']['application']['tags'][tag_uuid]
    good_url = url_for('test_notification_endpoint', _external=True).replace('http', 'json')
    edit_url = url_for("tags.form_tag_edit_submit", uuid=tag_uuid)

    # Something valid is saved
    res = client.post(edit_url, data={'title': 'Shops', 'notification_urls': good_url, 'notification_group_mode': 'add',
                                      'notification_body': 'Changed {{ watch_url }}', 'fetch_backend': 'system'},
                      follow_redirects=True)
    assert b'Updated' in res.data
    assert tag['notification_urls'] == [good_url] and tag['notification_group_mode'] == 'add'

    for field, bad_value, kept in (
            ('notification_urls', 'this-is-not-a-notification-url', [good_url]),
            ('notification_body', 'Changed {{ not_a_real_token }}', 'Changed {{ watch_url }}'),
            ('notification_group_mode', 'not-a-mode', 'add'),
            ('fetch_backend', 'html_no_such_fetcher', 'system'),
            ('tag_colour', 'red; } body { display: none', tag.get('tag_colour')),
    ):
        data = {'title': 'Renamed while saving something invalid', 'notification_urls': good_url,
                'notification_group_mode': 'add', 'notification_body': 'Changed {{ watch_url }}', 'fetch_backend': 'system'}
        data[field] = bad_value
        res = client.post(edit_url, data=data, follow_redirects=True)
        assert b'Updated' not in res.data, field
        assert tag.get(field) == kept, f"{field} was not saved"
        assert tag['title'] == 'Shops', f"{field}: nothing else of that save was kept either"

    datastore.data['settings']['application']['tags'].clear()

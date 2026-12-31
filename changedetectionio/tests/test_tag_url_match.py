#!/usr/bin/env python3
"""
Integration tests for auto-applying tags to watches by URL pattern matching.

Verifies:
 - A tag with url_match_pattern shows on the watch overview list (via get_all_tags_for_watch)
 - The auto-applied tag appears on the watch edit page
 - A watch whose URL does NOT match the pattern does not get the tag
"""

import json
from flask import url_for
from .util import set_original_response, live_server_setup


def test_tag_url_pattern_shows_in_overview(client, live_server, measure_memory_usage, datastore_path):
    """Tag with a matching url_match_pattern must appear in the watch overview row."""
    set_original_response(datastore_path=datastore_path)

    api_key = live_server.app.config['DATASTORE'].data['settings']['application'].get('api_access_token')

    # Create a tag with a URL match pattern
    res = client.post(
        url_for("tag"),
        data=json.dumps({"title": "Auto GitHub", "url_match_pattern": "*github.com*"}),
        headers={'content-type': 'application/json', 'x-api-key': api_key},
    )
    assert res.status_code == 201, res.data
    tag_uuid = res.json['uuid']

    # Add a watch that matches the pattern
    res = client.post(
        url_for("createwatch"),
        data=json.dumps({"url": "https://github.com/someuser/repo"}),
        headers={'content-type': 'application/json', 'x-api-key': api_key},
    )
    assert res.status_code == 201, res.data
    matching_watch_uuid = res.json['uuid']

    # Add a watch that does NOT match
    res = client.post(
        url_for("createwatch"),
        data=json.dumps({"url": "https://example.com/page"}),
        headers={'content-type': 'application/json', 'x-api-key': api_key},
    )
    assert res.status_code == 201, res.data
    non_matching_watch_uuid = res.json['uuid']

    # Watch overview — the tag label must appear in the matching watch's row
    res = client.get(url_for("watchlist.index"))
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    # The tag title should appear somewhere on the page (it's rendered per-watch via get_all_tags_for_watch)
    assert "Auto GitHub" in html, "Auto-matched tag title must appear in watch overview"

    # Verify via the datastore directly that get_all_tags_for_watch returns the pattern-matched tag
    datastore = live_server.app.config['DATASTORE']

    matching_tags = datastore.get_all_tags_for_watch(matching_watch_uuid)
    assert tag_uuid in matching_tags, "Pattern-matched tag must be returned for matching watch"

    non_matching_tags = datastore.get_all_tags_for_watch(non_matching_watch_uuid)
    assert tag_uuid not in non_matching_tags, "Pattern-matched tag must NOT appear for non-matching watch"


def test_auto_applied_tag_shows_on_watch_edit(client, live_server, measure_memory_usage, datastore_path):
    """The watch edit page must show auto-applied tags (from URL pattern) separately."""
    set_original_response(datastore_path=datastore_path)

    api_key = live_server.app.config['DATASTORE'].data['settings']['application'].get('api_access_token')

    res = client.post(
        url_for("tag"),
        data=json.dumps({"title": "Auto Docs", "url_match_pattern": "*docs.example.com*"}),
        headers={'content-type': 'application/json', 'x-api-key': api_key},
    )
    assert res.status_code == 201, res.data

    res = client.post(
        url_for("createwatch"),
        data=json.dumps({"url": "https://docs.example.com/guide"}),
        headers={'content-type': 'application/json', 'x-api-key': api_key},
    )
    assert res.status_code == 201, res.data
    watch_uuid = res.json['uuid']

    # Watch edit page must mention the auto-applied tag
    res = client.get(url_for("ui.ui_edit.edit_page", uuid=watch_uuid))
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    assert "Auto Docs" in html, "Auto-applied tag name must appear on watch edit page"
    assert "automatically applied" in html.lower() or "auto" in html.lower(), \
        "Watch edit page must indicate the tag is auto-applied by pattern"

    # Under the "Group tag" field, as a label in the group's colours that is a link to the group
    import re
    listed = re.search(r'<div class="pure-form-message auto-applied-groups">(.*?)</div>', html, re.S)
    assert listed, "The groups applied by their URL pattern are listed"
    assert "automatically applied by URL pattern" in listed.group(1)
    label = re.search(r'<a href="([^"]*)" class="tag-chip" title="([^"]*)"\s+style="([^"]*)"><span class="tag-chip-text">Auto Docs</span></a>', listed.group(1))
    assert label, listed.group(1)
    datastore = live_server.app.config['DATASTORE']
    tag_uuid = next(u for u, t in datastore.data['settings']['application']['tags'].items() if t['title'] == 'Auto Docs')
    assert label.group(1) == url_for('tags.form_tag_edit', uuid=tag_uuid)
    assert label.group(2) == '*docs.example.com*'
    from changedetectionio.blueprint.tags.colour import tag_display_colours
    colours = tag_display_colours(datastore.data['settings']['application']['tags'][tag_uuid])
    assert f"--tag-chip-bg: {colours['light']['bg']}" in label.group(3) and f"--tag-chip-dark-bg: {colours['dark']['bg']}" in label.group(3)

    # It is not in the field itself: the watch was not put in that group
    field = re.search(r'<input[^>]*name="tags"[^>]*>', html).group(0)
    assert 'Auto Docs' not in field

    # A group the watch was put in by hand is in the field and not in this list, whatever its pattern
    datastore.data['watching'][watch_uuid]['tags'] = [tag_uuid]
    html = client.get(url_for("ui.ui_edit.edit_page", uuid=watch_uuid)).get_data(as_text=True)
    assert 'auto-applied-groups' not in html
    assert 'value="Auto Docs"' in re.search(r'<input[^>]*name="tags"[^>]*>', html).group(0)


def test_multiple_pattern_tags_all_applied(client, live_server, measure_memory_usage, datastore_path):
    """A watch matching multiple tag patterns must receive all of them, not just the first."""
    set_original_response(datastore_path=datastore_path)

    api_key = live_server.app.config['DATASTORE'].data['settings']['application'].get('api_access_token')

    # Two tags with different patterns that both match the same URL
    res = client.post(
        url_for("tag"),
        data=json.dumps({"title": "Org Docs", "url_match_pattern": "*docs.*"}),
        headers={'content-type': 'application/json', 'x-api-key': api_key},
    )
    assert res.status_code == 201, res.data
    tag_docs_uuid = res.json['uuid']

    res = client.post(
        url_for("tag"),
        data=json.dumps({"title": "Org Python", "url_match_pattern": "*python*"}),
        headers={'content-type': 'application/json', 'x-api-key': api_key},
    )
    assert res.status_code == 201, res.data
    tag_python_uuid = res.json['uuid']

    # A third tag whose pattern does NOT match
    res = client.post(
        url_for("tag"),
        data=json.dumps({"title": "Org Rust", "url_match_pattern": "*rust-lang*"}),
        headers={'content-type': 'application/json', 'x-api-key': api_key},
    )
    assert res.status_code == 201, res.data
    tag_rust_uuid = res.json['uuid']

    # Watch URL matches both "docs" and "python" patterns but not "rust"
    res = client.post(
        url_for("createwatch"),
        data=json.dumps({"url": "https://docs.python.org/3/library/fnmatch.html"}),
        headers={'content-type': 'application/json', 'x-api-key': api_key},
    )
    assert res.status_code == 201, res.data
    watch_uuid = res.json['uuid']

    datastore = live_server.app.config['DATASTORE']
    resolved = datastore.get_all_tags_for_watch(watch_uuid)

    assert tag_docs_uuid in resolved, "First matching tag must be included"
    assert tag_python_uuid in resolved, "Second matching tag must be included"
    assert tag_rust_uuid not in resolved, "Non-matching tag must NOT be included"


def test_tag_url_pattern_watch_appears_under_tag_tab_filter(client, live_server, measure_memory_usage, datastore_path):
    """A watch that only received its tag via url_match_pattern (no manual tag assignment)
    must still appear when the watch list is filtered to that tag, same as a manually-tagged watch."""
    set_original_response(datastore_path=datastore_path)

    api_key = live_server.app.config['DATASTORE'].data['settings']['application'].get('api_access_token')

    # Auto-match tag
    res = client.post(
        url_for("tag"),
        data=json.dumps({"title": "Auto Gitlab", "url_match_pattern": "*gitlab.com*"}),
        headers={'content-type': 'application/json', 'x-api-key': api_key},
    )
    assert res.status_code == 201, res.data

    # Watch that matches the pattern, tagged only via regex (no manual "tags")
    res = client.post(
        url_for("createwatch"),
        data=json.dumps({"url": "https://gitlab.com/someuser/repo"}),
        headers={'content-type': 'application/json', 'x-api-key': api_key},
    )
    assert res.status_code == 201, res.data
    auto_tagged_watch_uuid = res.json['uuid']

    # Watch that does not match, must not show up under the tag's filtered view
    res = client.post(
        url_for("createwatch"),
        data=json.dumps({"url": "https://example.com/page"}),
        headers={'content-type': 'application/json', 'x-api-key': api_key},
    )
    assert res.status_code == 201, res.data
    non_matching_watch_uuid = res.json['uuid']

    # Filter the watch list by the tag's title, same as clicking its tab
    res = client.get(url_for("watchlist.index", tag="Auto Gitlab"))
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    assert auto_tagged_watch_uuid in html, \
        "Watch auto-tagged via url_match_pattern must appear when filtering by that tag's tab"
    assert non_matching_watch_uuid not in html, \
        "Non-matching watch must not appear when filtering by the tag's tab"


def test_groups_list_counts_watches_matched_by_url(client, live_server, measure_memory_usage, datastore_path):
    """"# Watches" in the list of groups counts what is in the group by hand and by URL pattern, each watch once."""
    import re
    datastore = live_server.app.config['DATASTORE']
    tags = datastore.data['settings']['application']['tags']
    several = datastore.add_tag('Several patterns')
    tags[several]['url_match_pattern'] = '*/shop-a/*, *item*, */shop-b/*'
    by_hand = datastore.add_tag('By hand')
    empty = datastore.add_tag('Empty')
    tags[empty]['url_match_pattern'] = '*/nothing-has-this/*'

    def add(path, *in_groups):
        datastore.add_watch(url=url_for('test_endpoint', _external=True) + path,
                            extras={'paused': True, 'tags': list(in_groups)})

    add('/shop-a/item')                  # two of the patterns match, still one watch
    add('/shop-b/other')
    add('/shop-a/other', several)        # by hand and by its URL
    add('/plain', several, by_hand)      # only by hand
    add('/unrelated')

    html = client.get(url_for("tags.tags_overview_page")).get_data(as_text=True)

    def count(uuid):
        return re.search(rf'<tr id="{uuid}".*?<td class="watch-count">([\d,]+)</td>', html, re.DOTALL).group(1)

    assert count(several) == '4'
    assert count(by_hand) == '1'
    assert count(empty) == '0'

    # The same watches the group's own watch list shows
    assert len(re.findall(r'<tr id="[0-9a-f-]{36}"', client.get(url_for("watchlist.index", tag=several)).get_data(as_text=True))) == 4

from flask import url_for
from bs4 import BeautifulSoup
import pytest


@pytest.mark.parametrize('title,page_title,expected', [
    ('Release notes <script>alert(1)</script>', 'Fetched title', 'Release notes <script>alert(1)</script>'),
    ('', 'Fetched title', 'Fetched title'),
    ('', '', 'https://example.com/releases'),
])
def test_diff_header_watch_label(client, title, page_title, expected):
    """The top line of the menu names the watch, so the page does not print the
    same URL twice: the watch's own title when it has one, the fetched page title
    next, and the URL only when neither is set."""
    datastore = client.application.config['DATASTORE']
    uuid = datastore.add_watch(url='https://example.com/releases', extras={
        'title': title, 'page_title': page_title, 'paused': True,
    })
    watch = datastore.data['watching'][uuid]
    watch.save_history_blob('First release', 1700000000, 'first')
    watch.save_history_blob('Second release', 1700000060, 'second')

    response = client.get(url_for('ui.ui_diff.diff_history_page', uuid=uuid))
    assert response.status_code == 200
    page = BeautifulSoup(response.data, 'html.parser')
    heading = page.select_one('.header .current-diff-url')
    assert heading.get_text(strip=True) == expected
    assert heading.find('script') is None
    # Clicking it still goes to the watched page - only the text changed.
    assert heading.get('href') == 'https://example.com/releases'
    # The separate heading this replaced is gone, so the bar is one row shorter.
    assert page.select_one('#diff-watch-title') is None
    assert page.select_one('#diff-header #diff-form') is not None
    assert page.select_one('#diff-header .tabs') is not None
    assert page.select_one('#diff-header #difference') is None
    assert 'Second release' in page.select_one('#difference').get_text()
    # The line is one line and fades out when it outgrows the bar, so the
    # untruncated text has to stay reachable on hover / long-press.
    assert expected in heading.get('title')


def test_diff_header_label_keeps_the_url_reachable(client):
    """A title covers the URL that used to be printed here, so the hover text has
    to carry both - otherwise the only way to read the URL is to follow it."""
    datastore = client.application.config['DATASTORE']
    uuid = datastore.add_watch(url='https://example.com/releases', extras={
        'title': 'Release notes', 'paused': True,
    })
    watch = datastore.data['watching'][uuid]
    watch.save_history_blob('First release', 1700000000, 'first')
    watch.save_history_blob('Second release', 1700000060, 'second')

    page = BeautifulSoup(client.get(url_for('ui.ui_diff.diff_history_page', uuid=uuid)).data,
                         'html.parser')
    link = page.select_one('.header .current-diff-url')
    hover = link.get('title')
    assert 'Release notes' in hover
    assert 'https://example.com/releases' in hover

    # Without a title the line already *is* the URL, so hover must not repeat it.
    untitled = datastore.add_watch(url='https://example.com/other', extras={'paused': True})
    other = datastore.data['watching'][untitled]
    other.save_history_blob('First', 1700000000, 'first')
    other.save_history_blob('Second', 1700000060, 'second')
    page = BeautifulSoup(client.get(url_for('ui.ui_diff.diff_history_page', uuid=untitled)).data,
                         'html.parser')
    link = page.select_one('.header .current-diff-url')
    assert link.get('title') == 'https://example.com/other'


def test_diff_header_heart_stays_in_the_markup(client):
    """The heart is folded away by a media query on this page, not removed from
    it - so it has to still be in the DOM. Its visibility is in diff.scss and
    cannot be seen from here."""
    datastore = client.application.config['DATASTORE']
    uuid = datastore.add_watch(url='https://example.com/releases', extras={'paused': True})
    watch = datastore.data['watching'][uuid]
    watch.save_history_blob('First release', 1700000000, 'first')
    watch.save_history_blob('Second release', 1700000060, 'second')

    page = BeautifulSoup(client.get(url_for('ui.ui_diff.diff_history_page', uuid=uuid)).data,
                         'html.parser')
    assert page.select_one('#heart-us') is not None


def _seeded_diff_page(client, **extras):
    datastore = client.application.config['DATASTORE']
    extras.setdefault('paused', True)
    uuid = datastore.add_watch(url='https://example.com/releases', extras=extras)
    watch = datastore.data['watching'][uuid]
    watch.save_history_blob('First release', 1700000000, 'first')
    watch.save_history_blob('Second release', 1700000060, 'second')
    response = client.get(url_for('ui.ui_diff.diff_history_page', uuid=uuid))
    assert response.status_code == 200
    return BeautifulSoup(response.data, 'html.parser')


def test_diff_filters_toggle_degrades_without_javascript(client):
    """The diff options collapse into a popover, but only once diff-overview.js
    has taken them over: the toggle ships hidden and the fieldset ships inline
    and inside the form, so with scripting off the options are still reachable
    and still submit."""
    page = _seeded_diff_page(client)

    toggle = page.select_one('#diff-form #diff-filters-toggle')
    assert toggle is not None
    # Inside a form, anything but type=button submits it.
    assert toggle.get('type') == 'button'
    assert toggle.get('aria-expanded') == 'false'
    assert toggle.get('aria-controls') == 'diff-style'

    options = page.select_one('#diff-form #diff-style')
    assert options is not None
    assert options.get('hidden') is None
    assert page.select_one('#diff-form #diff-style #ignoreWhitespace') is not None


def test_diff_version_arrows_are_named(client):
    """Only the arrow glyphs are visible in the compact bar, so each link has to
    carry the wording itself rather than lean on text the CSS hides."""
    page = _seeded_diff_page(client)

    for element_id in ('btn-previous', 'btn-next'):
        link = page.select_one(f'#keyboard-nav #{element_id}')
        assert link is not None
        assert link.get('aria-label')
        assert link.get('title') == link.get('aria-label')
        label = link.select_one('.keyboard-nav-label')
        assert label is not None
        # The accessible name has to be the same word the hidden label shows, so
        # that it comes from a msgid the catalogs already translate rather than a
        # longer phrase invented for this bar that only screen readers ever hear.
        assert link.get('aria-label') == label.get_text(strip=True)


def test_diff_minimap_is_named_as_a_map(client):
    """The bar above the difference is a map of where in the document the changes
    are, not a timeline: unnamed, the cells read as timestamps and people hover it
    expecting a date (#4550). It only renders for diffs over 100 lines."""
    datastore = client.application.config['DATASTORE']
    uuid = datastore.add_watch(url='https://example.com/long', extras={'paused': True})
    watch = datastore.data['watching'][uuid]
    watch.save_history_blob('\n'.join(f'line {i}' for i in range(150)), 1700000000, 'first')
    watch.save_history_blob('\n'.join(f'line {i}' for i in range(149)) + '\nlast', 1700000060, 'second')

    page = BeautifulSoup(client.get(url_for('ui.ui_diff.diff_history_page', uuid=uuid)).data, 'html.parser')
    minimap = page.select_one('#cell-diff-jump-visualiser')
    assert minimap is not None
    assert minimap.get('role') == 'img'
    assert minimap.get('aria-label')
    # Same wording in the tooltip and the accessible name, as on the arrows.
    assert minimap.get('title') == minimap.get('aria-label')


def test_difference_page_class_scopes_sticky_header(client):
    """The sticky top menu is styled off body.difference-page, so only the diff
    page may carry that class - the extract page shares the same blueprint."""
    datastore = client.application.config['DATASTORE']
    uuid = datastore.add_watch(url='https://example.com/releases', extras={'paused': True})
    watch = datastore.data['watching'][uuid]
    watch.save_history_blob('First release', 1700000000, 'first')
    watch.save_history_blob('Second release', 1700000060, 'second')

    diff = BeautifulSoup(client.get(url_for('ui.ui_diff.diff_history_page', uuid=uuid)).data,
                         'html.parser')
    assert 'difference-page' in diff.select_one('body').get('class')

    extract = client.get(url_for('ui.ui_diff.diff_history_page_extract_GET', uuid=uuid))
    assert extract.status_code == 200
    assert 'difference-page' not in BeautifulSoup(extract.data, 'html.parser').select_one('body').get('class')


def test_scrollable_title_script_is_global(client):
    """The top line is a scroll container whose fades are maintained by JS. The
    restock difference page and the image-SSIM preview page both render that line
    and neither loads diff-overview.js, so the script belongs in base.html - which
    is what putting it on a page with no title line at all demonstrates."""
    datastore = client.application.config['DATASTORE']
    uuid = datastore.add_watch(url='https://example.com/releases', extras={'paused': True})
    watch = datastore.data['watching'][uuid]
    watch.save_history_blob('First release', 1700000000, 'first')
    watch.save_history_blob('Second release', 1700000060, 'second')

    def scripts(response):
        assert response.status_code == 200
        page = BeautifulSoup(response.data, 'html.parser')
        return page, {s['src'] for s in page.select('script[src]')}

    page, srcs = scripts(client.get(url_for('ui.ui_diff.diff_history_page', uuid=uuid)))
    assert page.select_one('.header .current-diff-url') is not None
    script = page.select_one('script[src*="scrollable-title.js"]')
    assert script is not None
    # Deferred, so jQuery and the markup both exist by the time it runs.
    assert script.has_attr('defer')

    # The watch overview has no title line, and still serves the script: that is
    # only true of a base.html script, and it is what the other pages rely on.
    overview, srcs = scripts(client.get(url_for('watchlist.index')))
    assert overview.select_one('.header .current-diff-url') is None
    assert any('scrollable-title.js' in src for src in srcs)
    assert not any('diff-overview.js' in src for src in srcs)


def test_browser_tab_title_starts_with_what_the_page_is(client):
    """The browser tab's title starts with the watch's name: a narrow tab shows only the start. The edit page
    does not repeat the watch's address at the top, the address is the first field of its form"""
    datastore = client.application.config['DATASTORE']
    url = url_for('test_endpoint', _external=True)
    uuid = datastore.add_watch(url=url, extras={'title': 'Release notes', 'paused': True})

    page = BeautifulSoup(client.get(url_for('ui.ui_edit.edit_page', uuid=uuid)).data, 'html.parser')
    assert page.select_one('.header .current-diff-url') is None
    assert page.title.get_text() == 'Release notes - Edit - Change Detection'

    # A page that is not about one watch: what it is, then the app
    assert BeautifulSoup(client.get(url_for('settings.settings_page')).data, 'html.parser').title.get_text() == 'Settings - Change Detection'
    assert BeautifulSoup(client.get(url_for('watchlist.index')).data, 'html.parser').title.get_text() == 'Change Detection'


def test_recheck_all_says_how_many_paused_watches_it_left(client):
    """Recheck all leaves paused watches alone, and says so instead of only 'Queued 0 watches'"""
    datastore = client.application.config['DATASTORE']
    url = url_for('test_endpoint', _external=True)
    datastore.add_watch(url=url, extras={'paused': True})
    datastore.add_watch(url=url + '?b', extras={'paused': True})

    res = client.post(url_for('ui.form_watch_checknow'), follow_redirects=True)
    assert b'Queued 0 watches for rechecking. 2 paused watches were not queued.' in res.data


def test_watch_list_times_can_be_brought_up_to_date(client):
    """The list's "Checked" / "Changed" cells name the time they show and the page carries the server's table of
    words, so the page's script can word them again as time passes. The sum the script does with that table is
    done here too, and has to give what the server itself says for every age."""
    import json
    import re
    import time
    import timeago
    from changedetectionio.languages import timeago_wording

    datastore = client.application.config['DATASTORE']
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), extras={'paused': True})
    then = int(time.time()) - 600
    datastore.data['watching'][uuid]['last_checked'] = then

    html = client.get(url_for('watchlist.index')).data.decode()
    page = BeautifulSoup(html, 'html.parser')
    assert page.select_one('td.last-checked .innertext').get('data-timeago') == str(then)
    # Never changed: "Not yet" is not a time and is left alone
    assert page.select_one('td.last-changed .innertext').get('data-timeago') is None
    in_page = json.loads(re.search(r'const timeago_wording=(\[.*?\]);</script>', html).group(1))
    assert in_page == timeago_wording('en') and len(in_page) == 14

    def as_the_script_does(wording, diff):
        i = 0
        for step in (60, 60, 24, 7, 365 / 7 / 12, 12):
            if diff < step:
                break
            diff /= step
            i += 1
        diff = int(diff)
        i *= 2
        if diff > (9 if i == 0 else 1):
            i += 1
        text = wording[i]
        if isinstance(text, list):
            text = text[min(diff, len(text) - 1)]
        return text.replace('%s', str(diff))

    ages = [0, 5, 10, 59, 60, 119, 120, 3599, 3600, 7200, 86399, 86400, 3 * 86400, 7 * 86400, 20 * 86400,
            31 * 86400, 200 * 86400, 365 * 86400, 800 * 86400, 22 * 3600, 21 * 60, 5 * 365 * 86400]
    now = 1_800_000_000
    # A language worded by plain texts, one worded by the number, and the short wording
    for locale in ('en', 'ru'):
        wording = timeago_wording(locale)
        for age in ages:
            assert as_the_script_does(wording, age) == timeago.format(now - age, now, locale), (locale, age)
    assert as_the_script_does(timeago_wording('en', short=True), 120) == '2m ago'

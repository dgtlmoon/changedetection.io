"""Very basic checks of the HTML of the main pages: every tag that is opened is closed, no attribute is given
twice to one element, and an id is given to one element only. Not a validator, only what breaks a page quietly."""
import collections
from html.parser import HTMLParser

import pytest
from flask import url_for

VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}
# A browser closes these by itself, so leaving their end tag out is not a mistake
END_TAG_OPTIONAL = {'li', 'p', 'option', 'tr', 'td', 'th', 'thead', 'tbody', 'tfoot', 'dt', 'dd', 'optgroup',
                    'colgroup', 'html', 'head', 'body'}
# One of these inside another of the same is not allowed, and a browser moves it out
NOT_INSIDE_ITSELF = {'a', 'button', 'form', 'label'}


class _Checker(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.open_tags = []
        self.problems = []
        self.ids = collections.Counter()

    def handle_starttag(self, tag, attrs):
        line = self.getpos()[0]
        for name, count in collections.Counter(name for name, _ in attrs).items():
            if count > 1:
                self.problems.append(f'line {line}: <{tag}> has the attribute "{name}" {count} times')
        self.ids.update(value for name, value in attrs if name == 'id' and value)
        if tag in NOT_INSIDE_ITSELF and any(t == tag for t, _ in self.open_tags):
            self.problems.append(f'line {line}: <{tag}> inside another <{tag}>')
        # Inside an <svg> an element may close itself (<path ... />)
        in_svg = tag != 'svg' and any(t == 'svg' for t, _ in self.open_tags)
        if tag not in VOID and not (in_svg and self.get_starttag_text().rstrip().endswith('/>')):
            self.open_tags.append((tag, line))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID and self.open_tags and self.open_tags[-1][0] == tag:
            self.open_tags.pop()

    def handle_endtag(self, tag):
        line = self.getpos()[0]
        if tag in VOID:
            return
        if not any(t == tag for t, _ in self.open_tags):
            self.problems.append(f'line {line}: </{tag}> with no <{tag}> open')
            return
        while self.open_tags:
            opened, opened_line = self.open_tags.pop()
            if opened == tag:
                break
            if opened not in END_TAG_OPTIONAL:
                self.problems.append(f'line {line}: </{tag}> while <{opened}> (line {opened_line}) is still open')


def html_problems(html):
    checker = _Checker()
    checker.feed(html)
    checker.close()
    problems = checker.problems
    problems += [f'line {line}: <{tag}> is never closed' for tag, line in checker.open_tags if tag not in END_TAG_OPTIONAL]
    problems += [f'id "{name}" is on {count} elements' for name, count in checker.ids.items() if count > 1]
    return problems


@pytest.mark.parametrize("html, expected", [
    ('<div><p>fine</p><img src="x"><br></div>', None),
    ('<ul><li>one<li>two</ul>', None),
    ('<svg><path d="M0 0"/></svg>', None),
    ('<div><span>left open</div>', 'still open'),
    ('<div>never closed', 'never closed'),
    ('<p>closed twice</p></p>', 'with no <p> open'),
    ('<img alt="a" alt="b">', 'has the attribute "alt" 2 times'),
    ('<i id="x"></i><b id="x"></b>', 'id "x" is on 2 elements'),
    ('<label>RSS <description> body</label>', 'still open'),
    ('<a href="#">one <a href="#">two</a></a>', '<a> inside another <a>'),
])
def test_the_checker_itself(html, expected):
    problems = html_problems(html)
    if expected is None:
        assert not problems
    else:
        assert any(expected in problem for problem in problems), problems


def test_pages_have_no_broken_html(client, live_server, measure_memory_usage, datastore_path):
    datastore = client.application.config.get('DATASTORE')
    uuid = datastore.add_watch(url=url_for('test_endpoint', _external=True), tag='html check')
    # A second one, so anything given an id once per row would show
    datastore.add_watch(url=url_for('test_endpoint', _external=True) + '?second=1')
    tag_uuid = next(iter(datastore.data['settings']['application']['tags']))

    pages = [
        url_for("watchlist.index"),
        url_for("ui.ui_edit.edit_page", uuid=uuid),
        url_for("settings.settings_page"),
        url_for("settings.notifications.apprise"),
        url_for("imports.import_page"),
        url_for("backups.create"),
        url_for("backups.restore.restore"),
        url_for("tags.tags_overview_page"),
        url_for("tags.form_tag_edit", uuid=tag_uuid),
        url_for("ui.ui_queue.queue_page"),
    ]
    for page in pages:
        res = client.get(page, follow_redirects=True)
        assert res.status_code == 200, page
        assert not html_problems(res.data.decode()), page

    # The settings pages say what they are above their tabs
    assert b'<h2 class="edit-form-heading">Settings</h2>' in client.get(url_for("settings.settings_page")).data
    assert b'<h2 class="edit-form-heading">Settings</h2>' in client.get(url_for("settings.llm.llm_settings_page"), follow_redirects=True).data

    # section_title: the heading base.html draws above a page's content, once
    for page, heading in ((url_for("settings.notifications.apprise"), b'Notifications'),
                          (url_for("settings.notifications.queue"), b'Notifications: Activity / Queue'),
                          (url_for("backups.create"), b'Backups'),
                          (url_for("backups.restore.restore"), b'Backups'),
                          (url_for("tags.tags_overview_page"), b'Groups'),
                          (url_for("imports.import_page"), b'Import page watches')):
        res = client.get(page)
        assert b'<h2 class="edit-form-heading">' + heading + b'</h2>' in res.data, page
        assert res.data.count(b'edit-form-heading') == 1, page
    # A page that sets none has none (and no empty column around it)
    res = client.get(url_for("watchlist.index"))
    assert b'edit-form-heading' not in res.data and b'section-column' not in res.data

    # A label that names a tag shows it as text
    assert b'RSS &lt;description&gt; body built from' in client.get(url_for("settings.settings_page")).data

    datastore.delete(uuid)

"""The "Sitemap XML" import: by URL or with the XML pasted, a list of pages or an index of other sitemaps"""
import gzip
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from flask import url_for

from .util import delete_all_watches

NS = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'


def index(*urls):
    return f'<sitemapindex {NS}>' + ''.join(
        f'<sitemap><loc>\n {u} </loc><lastmod>2026-12-27T14:00:02+00:00</lastmod></sitemap>' for u in urls) + '</sitemapindex>'


def urlset(*urls):
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset {NS} xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">'
            + ''.join(f'<url><loc>{u}</loc><priority>1.0</priority><image:image><image:loc>{u}/image.png</image:loc></image:image></url>'
                      for u in urls) + '</urlset>')


@pytest.fixture
def site():
    """A site of its own: .files is {path: content}, .requested the paths that were asked for"""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.requested.append(self.path)
            self.server.sent_headers[self.path] = dict(self.headers)
            content = self.server.files.get(self.path)
            self.send_response(403 if content is None else 200)
            self.end_headers()
            self.wfile.write(content if isinstance(content, bytes) else (content or 'Go away').encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.files, server.requested, server.sent_headers = {}, [], {}
    server.url = f'http://localhost:{server.server_port}'
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def nothing_is_checked(client):
    """Only what is imported matters here"""
    client.application.config['DATASTORE'].data['settings']['application']['all_paused'] = True


def do_import(client, **data):
    return client.post(url_for('imports.import_page'), data=data, follow_redirects=True)


def watched(client):
    return sorted(w['url'] for w in client.application.config['DATASTORE'].data['watching'].values())


def test_tab_is_there(client, live_server, measure_memory_usage, datastore_path):
    client.application.config['DATASTORE'].add_tag('Existing group')
    res = client.get(url_for('imports.import_page'))
    for expected in (b'#sitemap-xml', b'name="sitemap_url"', b'name="sitemap_xml"', b'name="sitemap_groups"', b'name="sitemap_only_urls"', b'Existing group'):
        assert expected in res.data


def test_url_of_an_index_is_followed_all_the_way_down(client, live_server, measure_memory_usage, datastore_path, site):
    site.files = {
        # Also itself, and one that is there twice
        '/sitemap_index.xml': index(f'{site.url}/sub_index.xml', f'{site.url}/a.xml', f'{site.url}/sitemap_index.xml', f'{site.url}/a.xml'),
        '/sub_index.xml': index(f'{site.url}/b.xml.gz', f'{site.url}/sitemap_index.xml'),
        '/a.xml': urlset(f'{site.url}/page-1', f'{site.url}/page-2?a=1&amp;b=2'),
        '/b.xml.gz': gzip.compress(urlset(f'{site.url}/page-1', f'{site.url}/page-3').encode()),
    }
    res = do_import(client, sitemap_url=f' {site.url}/sitemap_index.xml ', sitemap_groups='Shop, new group')
    assert b'3 Imported from sitemap' in res.data
    assert watched(client) == [f'{site.url}/page-1', f'{site.url}/page-2?a=1&b=2', f'{site.url}/page-3']
    # Each sitemap once
    assert sorted(site.requested) == ['/a.xml', '/b.xml.gz', '/sitemap_index.xml', '/sub_index.xml']

    datastore = client.application.config['DATASTORE']
    for uuid in datastore.data['watching']:
        assert {t['title'] for t in datastore.get_all_tags_for_watch(uuid).values()} == {'Shop', 'new group'}

    # Again: only what is new
    site.files['/a.xml'] = urlset(f'{site.url}/page-1', f'{site.url}/page-4')
    res = do_import(client, sitemap_url=f'{site.url}/sitemap_index.xml', sitemap_groups='Later')
    assert b'1 Imported from sitemap' in res.data and b'2 Skipped' in res.data
    assert len(watched(client)) == 4
    # and the ones that were there keep their own groups, a group can bring settings along
    for watch in datastore.data['watching'].values():
        expected = {'Later'} if watch['url'].endswith('/page-4') else {'Shop', 'new group'}
        assert {t['title'] for t in datastore.get_all_tags_for_watch(watch['uuid']).values()} == expected
    delete_all_watches(client)


def test_pasted_xml_of_an_index(client, live_server, measure_memory_usage, datastore_path, site):
    site.files = {'/sitemap_0.xml': urlset(f'{site.url}/page-1')}
    # As it is copied from a browser
    text = 'This XML file does not appear to have any style information associated with it.\n' + index(f'{site.url}/sitemap_0.xml')
    res = do_import(client, sitemap_xml=text)
    assert b'1 Imported from sitemap' in res.data
    assert watched(client) == [f'{site.url}/page-1']
    delete_all_watches(client)


def test_pasted_xml_of_pages(client, live_server, measure_memory_usage, datastore_path, site):
    # No declaration, no namespace, another encoding than it really is
    for text in (urlset(f'{site.url}/página'), f'<urlset><url><loc>{site.url}/página</loc></url></urlset>',
                 urlset(f'{site.url}/página').replace('UTF-8', 'ISO-8859-1')):
        res = do_import(client, sitemap_xml=text)
        assert b'1 Imported from sitemap' in res.data
        assert watched(client) == [f'{site.url}/página']
        delete_all_watches(client)
    assert not site.requested


def test_only_urls_containing(client, live_server, measure_memory_usage, datastore_path, site, monkeypatch):
    from changedetectionio.blueprint.imports.importer import import_sitemap_xml
    pages = [f'{site.url}/{path}' for path in ('Products/1', 'products/2', 'blog/3', 'about', 'news/4.html', 'news/5.pdf')]
    # The sitemaps of an index are read whatever their own address is
    site.files = {'/i.xml': index(f'{site.url}/a.xml'), '/a.xml': urlset(*pages)}
    # and what is left out does not count for the limit
    monkeypatch.setattr(import_sitemap_xml, 'MAX_WATCHES', 2)

    # No matter the case, one of several is enough, wildcards are for the whole URL. As in the URL patterns of a group
    for only, expected in ((' /products/ ', pages[:2]), ('/blog/, about', pages[2:4]), ('*/news/*.html', pages[4:5])):
        res = do_import(client, sitemap_url=f'{site.url}/i.xml', sitemap_only_urls=only)
        assert f'{len(expected)} Imported from sitemap'.encode() in res.data
        assert f'{len(pages) - len(expected)} Skipped'.encode() in res.data
        assert b'import it again for the rest' not in res.data
        assert watched(client) == sorted(expected)
        delete_all_watches(client)


def test_only_urls_containing_matches_nothing(client, live_server, measure_memory_usage, datastore_path, site):
    script = '"><script>alert(1)</script>'
    for only in ('/prodcuts/', script):
        res = do_import(client, sitemap_xml=urlset(f'{site.url}/products/1', f'{site.url}/products/2'), sitemap_only_urls=only)
        assert b'None of the 2 pages in the sitemap' in res.data and b'0 Imported' not in res.data
        assert script.encode() not in res.data
        assert not watched(client)
    # Still there to correct
    res = do_import(client, sitemap_xml=urlset(f'{site.url}/products/1'), sitemap_only_urls='/prodcuts/')
    assert b'value="/prodcuts/"' in res.data and f'{site.url}/products/1'.encode() in res.data


def test_url_of_a_robots_txt(client, live_server, measure_memory_usage, datastore_path, site):
    site.files = {
        '/Robots.txt': '\ufeffsitemap: ' + f"""{site.url}/a.xml\r
User-agent: *\r
Disallow: /private  # not a Sitemap: {site.url}/no.xml\r
# Sitemap: {site.url}/no.xml\r
Sitemap:\r
  SITEMAP :{site.url}/i%20ndex.xml # the index\r
Sitemap: /relative.xml""",
        '/a.xml': urlset(f'{site.url}/page-1'),
        '/i%20ndex.xml': index(f'{site.url}/b.xml'),
        '/b.xml': urlset(f'{site.url}/page-2'),
        '/relative.xml': urlset(f'{site.url}/page-3'),
    }
    res = do_import(client, sitemap_url=f'{site.url}/Robots.txt')
    assert b'3 Imported from sitemap' in res.data
    assert watched(client) == [f'{site.url}/page-{n}' for n in (1, 2, 3)]
    assert sorted(site.requested) == ['/Robots.txt', '/a.xml', '/b.xml', '/i%20ndex.xml', '/relative.xml']
    delete_all_watches(client)

    for content in ('User-agent: *\nDisallow:', ''):
        site.files['/robots.txt'] = content
        assert b'no sitemap is listed in it' in do_import(client, sitemap_url=f'{site.url}/robots.txt').data


def test_robots_txt_can_not_lead_to_a_private_address(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    from changedetectionio.blueprint.imports.sitemap import SitemapReader, fetcher_for_import

    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')
    with client.application.test_request_context():
        real_fetch = fetcher_for_import(client.application.config['DATASTORE'])
        # Only the robots.txt itself is from a public site
        reader = SitemapReader(fetch=lambda url, *args: b'Sitemap: http://169.254.169.254/latest'
                               if url == 'http://public.test/robots.txt' else real_fetch(url, *args))
        assert not list(reader.urls(sitemap_url='http://public.test/robots.txt'))
    assert [url for url, _ in reader.errors] == ['http://169.254.169.254/latest']


def test_url_and_xml_together(client, live_server, measure_memory_usage, datastore_path, site):
    site.files = {'/sitemap.xml': urlset(f'{site.url}/from-url')}
    do_import(client, sitemap_url=f'{site.url}/sitemap.xml', sitemap_xml=urlset(f'{site.url}/pasted'))
    assert watched(client) == [f'{site.url}/from-url', f'{site.url}/pasted']
    delete_all_watches(client)


@pytest.mark.parametrize('content,expected', [
    (None, b'HTTP 403'),
    ('<html><body>Hello</body></html>', b'not a sitemap XML'),
    ('<urlset><url><loc>http://localhost/cut-off</loc>', b'not a sitemap XML'),
    ('', b'not a sitemap XML'),
    # mtime: the time would be in the name of the test, and has to be the same in every pytest-xdist worker
    (gzip.compress(b'<urlset></urlset>', mtime=0)[:-12], b'not a sitemap XML'),
])
def test_what_can_not_be_read(client, live_server, measure_memory_usage, datastore_path, site, content, expected):
    site.files = {} if content is None else {'/sitemap.xml': content}
    res = do_import(client, sitemap_url=f'{site.url}/sitemap.xml', sitemap_groups='Kept')
    assert b'Could not read' in res.data and expected in res.data
    # (it would cover the error)
    assert b'0 Imported' not in res.data
    # Still there to correct
    assert f'value="{site.url}/sitemap.xml"'.encode() in res.data and b'value="Kept"' in res.data
    assert not watched(client)


def test_one_sitemap_of_the_index_fails(client, live_server, measure_memory_usage, datastore_path, site):
    site.files = {'/i.xml': index(*[f'{site.url}/gone-{n}.xml' for n in range(5)], f'{site.url}/a.xml'),
                  '/a.xml': urlset(f'{site.url}/page')}
    res = do_import(client, sitemap_url=f'{site.url}/i.xml')
    assert b'1 Imported from sitemap' in res.data
    assert res.data.count(b'Could not read') == 3 and b'2 more sitemaps' in res.data
    delete_all_watches(client)


def test_content_of_the_sitemap_is_not_trusted(client, live_server, measure_memory_usage, datastore_path, site):
    res = do_import(client, sitemap_xml=urlset(
        'file:///etc/passwd', 'javascript:alert(1)', 'source:https://localhost/', '/relative', 'https://changedetection.io/share/abc',
        f'{site.url}/{{{{ 7*7 }}}}'.replace(' ', ''), f'{site.url}/ok'))
    assert b'5 Skipped' in res.data
    assert watched(client) == [f'{site.url}/%7B%7B7*7%7D%7D', f'{site.url}/ok']
    delete_all_watches(client)

    # Entities are never filled in
    do_import(client, sitemap_xml=f'<!DOCTYPE urlset [<!ENTITY x SYSTEM "file:///etc/passwd">]><urlset><url><loc>{site.url}/&x;</loc></url></urlset>')
    assert not [url for url in watched(client) if 'root' in url]
    delete_all_watches(client)


def test_nothing_of_the_sitemap_runs_in_the_page(client, live_server, measure_memory_usage, datastore_path, site):
    script = '<script>alert(1)</script>'
    attribute = '" onfocus="alert(1)" x="'
    escaped = script.replace('<', '&lt;').replace('>', '&gt;')

    # In the error, and in the fields that are shown again
    for data in ({'sitemap_url': f'{site.url}/{script}{attribute}', 'sitemap_groups': f'{script}{attribute}'},
                 {'sitemap_xml': f'</textarea>{script}'},
                 # An address in an index, which is in the error when it can't be read
                 {'sitemap_xml': index(f'{site.url}/{escaped}')}):
        page = do_import(client, **data).data.decode()
        assert 'Could not read' in page
        assert script not in page and attribute not in page

    # As the address of a page
    do_import(client, sitemap_xml=urlset(f'{site.url}/{escaped}', 'javascript:alert(1)', f'{site.url}/&quot; onfocus=&quot;alert(1)',
                                         f'{site.url}/?a=&quot;onfocus=alert(1)'))
    page = client.get(url_for('watchlist.index')).data.decode()
    assert script not in page and 'javascript:alert' not in page and '"onfocus=' not in page and '" onfocus=' not in page
    delete_all_watches(client)


def test_private_addresses_are_refused(client, live_server, measure_memory_usage, datastore_path, site, monkeypatch):
    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')
    site.files = {'/sitemap.xml': urlset(f'{site.url}/page')}
    do_import(client, sitemap_url=f'{site.url}/sitemap.xml')
    do_import(client, sitemap_xml=index(f'{site.url}/sitemap.xml'))
    for address in ('127.0.0.1', '[::1]', '2130706433', '10.0.0.1', '169.254.169.254'):
        res = do_import(client, sitemap_xml=index(f'http://{address}:{site.server_port}/sitemap.xml'))
        assert b'Could not read' in res.data
    assert not site.requested and not watched(client)


def test_redirect_to_a_private_address_is_refused(client, live_server, measure_memory_usage, datastore_path, monkeypatch):
    """A public site can't send the import to the inside"""
    import requests
    from changedetectionio.blueprint.imports.sitemap import SitemapReader, fetcher_for_import
    from changedetectionio.content_fetchers import requests as fetcher_module

    monkeypatch.setenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')
    # The first address counts as public, without asking any DNS
    monkeypatch.setattr(fetcher_module, 'is_fetch_url_allowed', lambda url: (True, ''))
    asked = []

    def answer(self, method, url, **kwargs):
        asked.append(url)
        r = requests.Response()
        r.status_code, r.url, r.headers['Location'] = 302, url, 'http://169.254.169.254/sitemap.xml'
        return r

    monkeypatch.setattr(requests.Session, 'request', answer)
    with client.application.test_request_context():
        reader = SitemapReader(fetch=fetcher_for_import(client.application.config['DATASTORE']))
        assert not list(reader.urls(sitemap_url='http://public.test/sitemap.xml'))
    assert asked == ['http://public.test/sitemap.xml']
    assert 'Redirect blocked' in reader.errors[0][1]


def test_headers_of_the_settings_are_sent(client, live_server, measure_memory_usage, datastore_path, site):
    datastore = client.application.config['DATASTORE']
    datastore.browser_config_store.upsert('html_requests', label='Plain HTTP', base_fetcher='html_requests',
                                          browser_config={'user_agent': 'Some browser'})
    datastore.data['settings']['headers'] = {'X-From-Settings': 'yes'}
    do_import(client, sitemap_url=f'{site.url}/sitemap.xml')
    assert site.sent_headers['/sitemap.xml']['User-Agent'] == 'Some browser'
    assert site.sent_headers['/sitemap.xml']['X-From-Settings'] == 'yes'


def test_limits(client, live_server, measure_memory_usage, datastore_path, site, monkeypatch):
    from changedetectionio.blueprint.imports.importer import import_sitemap_xml
    monkeypatch.setattr(import_sitemap_xml, 'MAX_WATCHES', 2)
    xml = urlset(*[f'{site.url}/{n}' for n in range(5)])
    assert b'import it again for the rest' in do_import(client, sitemap_xml=xml).data
    assert len(watched(client)) == 2
    do_import(client, sitemap_xml=xml)
    assert b'import it again for the rest' not in do_import(client, sitemap_xml=xml).data
    assert len(watched(client)) == 5

    monkeypatch.setenv('PAGE_WATCH_LIMIT', '6')
    res = do_import(client, sitemap_xml=urlset(f'{site.url}/a', f'{site.url}/b'))
    assert res.data.count(b'Watch limit reached') == 1 and len(watched(client)) == 6
    delete_all_watches(client)


def test_time_limit():
    from changedetectionio.blueprint.imports.sitemap import SitemapReader

    reader = SitemapReader(fetch=lambda *args: pytest.fail("Out of time"), max_seconds=0)
    assert list(reader.urls(sitemap_url='http://localhost/sitemap.xml')) == [] and reader.out_of_time


def test_unpacked_size_is_limited(monkeypatch):
    from changedetectionio.blueprint.imports import sitemap

    monkeypatch.setattr(sitemap, 'MAX_BYTES', 1000)
    monkeypatch.setattr(sitemap, 'gettext', str)
    with pytest.raises(sitemap.SitemapError, match='too large'):
        sitemap.gunzip(gzip.compress(b'<urlset>' + b' ' * 100_000))

"""Reads sitemaps for the "Sitemap XML" import: every page address in them, also of the sitemaps that a sitemap index
lists, however deep. Or of those in the robots.txt of a site. https://www.sitemaps.org/protocol.html

The files are written by somebody else's site: no DTD, no entities, a limit on the size after decompression, never the
same sitemap twice, and an end to the time it may take.
"""
import io
import time
import zlib
from collections import deque
from urllib.parse import urljoin, urlsplit

from flask_babel import gettext

MAX_BYTES = 50 * 1024 * 1024  # From the protocol, for one file (unpacked)
MAX_SECONDS = 45  # For all of them. The person importing is waiting, and a reverse proxy often gives up after 60


class SitemapError(Exception):
    """This file can't be used, str() says why"""


def gunzip(content):
    """sitemap.xml.gz is a file that is gzipped (not a compressed answer, the HTTP client unpacks that)"""
    out = bytearray()
    while content.startswith(b'\x1f\x8b'):
        # One file can be several gzip parts after another
        unpack = zlib.decompressobj(wbits=31)
        try:
            out += unpack.decompress(content, MAX_BYTES + 1 - len(out))
        except zlib.error as e:
            raise SitemapError(gettext("not a sitemap XML")) from e
        if len(out) > MAX_BYTES:
            raise SitemapError(gettext("the file is too large"))
        if not unpack.eof:
            raise SitemapError(gettext("not a sitemap XML"))
        content = unpack.unused_data
    return bytes(out) or content


def parse_sitemap(content, encoding=None):
    """bytes of one file -> (is it a sitemap index, [addresses in it])

    encoding: when it is known to be another than the XML says"""
    from lxml import etree
    from changedetectionio.html_tools import lxml_guard

    content = gunzip(content).lstrip(b'\xef\xbb\xbf \t\r\n')
    root = None
    is_index = False
    found = []

    def name_of(element):
        # With any namespace, or none: many sitemaps have a wrong one
        return etree.QName(element).localname.lower()

    try:
        with lxml_guard():
            for event, element in etree.iterparse(io.BytesIO(content), events=('start', 'end'), encoding=encoding,
                                                  resolve_entities=False, no_network=True, load_dtd=False,
                                                  remove_comments=True, remove_pis=True):
                if root is None:
                    root = element
                    if name_of(root) not in ('urlset', 'sitemapindex'):
                        raise SitemapError(gettext("not a sitemap XML"))
                    is_index = name_of(root) == 'sitemapindex'
                    continue
                if event != 'end' or name_of(element) != ('sitemap' if is_index else 'url'):
                    continue
                for child in element:
                    # Only its own namespace, <image:loc> is not the address of a page
                    if child.tag == element.tag[:element.tag.rfind('}') + 1] + 'loc' and child.text and child.text.strip():
                        found.append(child.text.strip())
                # Let go of what was read, a file can be 50 MB
                element.clear()
                while element.getprevious() is not None:
                    del element.getparent()[0]
    except etree.XMLSyntaxError as e:
        raise SitemapError(gettext("not a sitemap XML")) from e
    return is_index, found


def is_robots_txt(url):
    try:
        return 'robots.txt' in urlsplit(url).path.lower()
    except ValueError:
        return False


def sitemaps_in_robots_txt(content, robots_url):
    """The addresses after "Sitemap:" (in any case, on any line of the file)

    Not with urllib.robotparser: it decodes the %20 and such in them, that can be another address"""
    found = []
    for line in content.decode('utf-8-sig', errors='replace').splitlines():
        name, _, value = line.partition(':')
        address = value.split()
        if name.strip().lower() == 'sitemap' and address and not address[0].startswith('#'):
            try:
                # It should be a whole address, but some write only /sitemap.xml
                found.append(urljoin(robots_url, address[0]))
            except ValueError:
                # Not a URL, that is said when it is fetched
                found.append(address[0])
    if not found:
        raise SitemapError(gettext("no sitemap is listed in it"))
    return found


def is_page_url(url):
    """An address that a sitemap may add as a watch"""
    try:
        parts = urlsplit(url)
        # A share link brings the settings of a watch along, that is for a person to add
        return parts.scheme.lower() in ('http', 'https') and bool(parts.hostname) \
            and not url.lower().startswith('https://changedetection.io/share/')
    except ValueError:
        return False


class SitemapReader:
    """Goes through sitemaps and the ones listed in them. After (or during) urls():

    errors: [(address or '' for the pasted XML, why it could not be read)]
    out_of_time: True when there were more to read"""

    def __init__(self, fetch, max_seconds=MAX_SECONDS):
        """fetch(url, site_url, timeout) -> bytes, or raises SitemapError"""
        self.fetch = fetch
        self.max_seconds = max_seconds
        self.errors = []
        self.out_of_time = False

    def urls(self, sitemap_url='', xml=''):
        """The address of a sitemap, the XML of one, or both. Each can be a list of pages or an index of other
        sitemaps, that is seen from the file. The address can also be of a robots.txt that lists them. Yields each page address once."""
        deadline = time.monotonic() + self.max_seconds
        waiting = deque()  # (address of a sitemap, the address that led to it)
        sitemaps_seen = set()
        pages_seen = set()

        def pages_in(content, site_url, encoding=None):
            is_index, found = parse_sitemap(content, encoding=encoding)
            for url in found:
                if is_index:
                    waiting.append((url, site_url or url))
                    continue
                # Written by somebody else's site, so never Jinja2. { and } are not valid in a URL, it is the same one
                url = url.replace('{', '%7B').replace('}', '%7D')
                if url not in pages_seen:
                    pages_seen.add(url)
                    yield url

        if sitemap_url.strip():
            waiting.append((sitemap_url.strip(), sitemap_url.strip()))
        if xml.strip():
            # Browsers have a line of text above the XML, which is copied along
            xml = xml[max(xml.find('<'), 0):]
            try:
                yield from pages_in(xml.encode('utf-8', errors='replace'), site_url=None, encoding='utf-8')
            except SitemapError as e:
                self.errors.append(('', str(e)))

        while waiting:
            url, site_url = waiting.popleft()
            if url in sitemaps_seen:
                continue
            sitemaps_seen.add(url)
            seconds_left = deadline - time.monotonic()
            if seconds_left <= 0:
                self.out_of_time = True
                return
            try:
                content = self.fetch(url, site_url, seconds_left)
                if is_robots_txt(url):
                    waiting.extend((listed, site_url) for listed in sitemaps_in_robots_txt(content, url))
                else:
                    yield from pages_in(content, site_url)
            except SitemapError as e:
                self.errors.append((url, str(e)))


def fetcher_for_import(datastore):
    """The fetch() for SitemapReader: with the plain HTTP client, the default proxy and the headers of the settings.
    Like a watch it is never let to a private address, unless that is allowed."""
    from changedetectionio.content_fetchers.exceptions import UrlFetchFailed
    from changedetectionio.content_fetchers.requests import fetcher
    from changedetectionio.processors.base import difference_detection_processor, request_headers_for
    from changedetectionio.validate_url import settings_proxies_may_be_private

    proxy_id = datastore.get_system_proxy()
    refused, _, _ = difference_detection_processor.settings_endpoints_checked(datastore, proxy_id, None)
    proxy = datastore.proxy_list.get(proxy_id) if proxy_id else {}
    client = fetcher(proxy_override=proxy.get('url'))
    if proxy.get('from_settings'):
        client.proxy_may_be_private = settings_proxies_may_be_private()

    browser_config = datastore.browser_config_store.engine_and_config('html_requests')[2]
    headers = request_headers_for(datastore, browser_config)
    timeout = browser_config.effective_timeout(MAX_SECONDS)

    def fetch(url, site_url, seconds_left):
        if refused:
            raise SitemapError(refused)
        try:
            response = client.fetch_url_sync(url=url, site_url=site_url, request_headers=headers,
                                             timeout=min(int(timeout), seconds_left), max_bytes=MAX_BYTES)
        except UrlFetchFailed as e:
            raise SitemapError(str(e)) from e
        except ValueError as e:
            # Not a URL, such as http://[oops
            raise SitemapError(str(e)) from e
        if response.status_code != 200:
            raise SitemapError(f"HTTP {response.status_code}")
        return response.content

    return fetch

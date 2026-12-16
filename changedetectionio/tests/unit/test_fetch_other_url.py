#!/usr/bin/env python3

"""fetch_other_url(): the URLs a processor fetches next to the watch's own are chosen by the watched site, so they get
the same protection as the watch's URL, and none of its secrets when they are somewhere else.

Servers on loopback stand in for the sites: another port is another site.
"""

import gzip
import http.server
import threading
import time
import unittest
from unittest.mock import patch

from changedetectionio.content_fetchers.exceptions import OtherUrlFetchFailed
from changedetectionio.content_fetchers.requests import fetcher

HEADERS = {'Authorization': 'Bearer secret', 'Cookie': 'session=secret', 'X-Api-Key': 'secret', 'User-Agent': 'the-agent'}
SECRET_HEADERS = ('Authorization', 'Cookie', 'X-Api-Key')


class _Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append((self.path, dict(self.headers)))
        headers, status, body = {}, 200, b'hello'
        if self.path.startswith('/to?'):
            status, body, headers = 302, b'', {'Location': self.path[4:]}
        elif self.path == '/loop':
            status, body, headers = 302, b'', {'Location': '/loop'}
        elif self.path == '/404':
            status, body = 404, b'nothing here'
        elif self.path == '/bomb':
            # 20 MB of zeros in about 20 KB
            body, headers = gzip.compress(b'\0' * 20_000_000), {'Content-Encoding': 'gzip'}
        elif self.path == '/drip':
            # Never long enough between two bytes for a read timeout
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(100):
                    self.wfile.write(b'x' * 70_000)
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass
            return
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def log_message(self, *args):
        pass


class TestFetchOtherUrl(unittest.TestCase):

    def _site(self):
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Site)
        server.daemon_threads = True
        server.seen = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    def setUp(self):
        self.watched, self.watched_url = self._site()
        self.other, self.other_url = self._site()
        self._env(ALLOW_IANA_RESTRICTED_ADDRESSES='true')

    def _env(self, **env):
        p = patch.dict('os.environ', env)
        p.start()
        self.addCleanup(p.stop)

    def _fetch(self, url, **kwargs):
        args = dict(site_url=self.watched_url, request_headers=dict(HEADERS), timeout=5, max_bytes=1_000_000)
        args.update(kwargs)
        return fetcher().fetch_other_url_sync(url=url, **args)

    def test_answer(self):
        r = self._fetch(f"{self.watched_url}/a")
        self.assertEqual((r.status_code, r.content, r.url), (200, b'hello', f"{self.watched_url}/a"))
        self.assertEqual(r.headers['content-length'], '5')

    def test_an_error_status_is_an_answer(self):
        r = self._fetch(f"{self.watched_url}/404")
        self.assertEqual((r.status_code, r.content), (404, b'nothing here'))

    def test_says_where_it_was_redirected_to(self):
        self.assertEqual(self._fetch(f"{self.watched_url}/to?/landing").url, f"{self.watched_url}/landing")

    def test_redirect_loop(self):
        with self.assertRaisesRegex(OtherUrlFetchFailed, 'Too many redirects'):
            self._fetch(f"{self.watched_url}/loop")

    def test_the_watchs_site_gets_the_watchs_headers(self):
        self._fetch(f"{self.watched_url}/a")
        for name in HEADERS:
            self.assertEqual(self.watched.seen[0][1].get(name), HEADERS[name])

    def test_another_site_does_not(self):
        self._fetch(f"{self.other_url}/a")
        self._fetch(f"{self.watched_url}/to?{self.other_url}/b")
        self.assertEqual([path for path, _ in self.other.seen], ['/a', '/b'])
        for _, sent in self.other.seen:
            self.assertEqual(sent.get('User-Agent'), 'the-agent')
            for name in SECRET_HEADERS:
                self.assertNotIn(name, sent)

    def test_private_addresses_are_refused(self):
        self._env(ALLOW_IANA_RESTRICTED_ADDRESSES='false')
        for url in (f"{self.watched_url}/a", 'http://169.254.169.254/latest/meta-data/', 'http://localhost/'):
            with self.subTest(url), self.assertRaises(OtherUrlFetchFailed):
                self._fetch(url)
        self.assertEqual(self.watched.seen, [])

    def test_private_addresses_are_refused_after_a_redirect(self):
        # Only the watched site's address is allowed, what it redirects to is not
        self._env(ALLOW_IANA_RESTRICTED_ADDRESSES='false', ALLOW_IANA_PRIVATE_HOSTS='127.0.0.1')
        with self.assertRaisesRegex(OtherUrlFetchFailed, 'Redirect blocked'):
            self._fetch(f"{self.watched_url}/to?http://127.0.0.2:{self.other.server_address[1]}/a")
        self.assertEqual(self.other.seen, [])

    def test_the_address_is_checked_again_when_it_connects(self):
        # DNS rebinding: public for the check before, private for the connection
        self._env(ALLOW_IANA_RESTRICTED_ADDRESSES='false')
        with patch('changedetectionio.content_fetchers.requests.is_fetch_url_allowed', return_value=(True, '')):
            with self.assertRaisesRegex(OtherUrlFetchFailed, 'refused'):
                self._fetch(f"{self.watched_url}/a")
        self.assertEqual(self.watched.seen, [])

    def test_only_http(self):
        # ALLOW_FILE_URI is about what the owner of the app enters as the watch's URL
        self._env(ALLOW_FILE_URI='true')
        for url in ('file:///etc/passwd', 'source:http://127.0.0.1/', 'ftp://127.0.0.1/', '/relative', '', None):
            with self.subTest(url), self.assertRaisesRegex(OtherUrlFetchFailed, 'Only http'):
                self._fetch(url)

    def test_jinja2_in_it_is_not_rendered(self):
        with patch('changedetectionio.jinja2_custom.render', side_effect=AssertionError('rendered')):
            r = self._fetch(f"{self.watched_url}/{{{{7*7}}}}/{{%25now%25}}")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('49', self.watched.seen[0][0])

    def test_too_large_counts_after_decompression(self):
        with self.assertRaises(OtherUrlFetchFailed) as e:
            self._fetch(f"{self.watched_url}/bomb")
        self.assertTrue(e.exception.too_large)
        self.assertEqual(len(self._fetch(f"{self.watched_url}/bomb", max_bytes=20_000_000).content), 20_000_000)

    def test_only_the_status_code(self):
        r = self._fetch(f"{self.watched_url}/bomb", read_body=False)
        self.assertEqual((r.status_code, r.content), (200, b''))

    def test_timeout_is_for_all_of_it(self):
        started = time.monotonic()
        with self.assertRaisesRegex(OtherUrlFetchFailed, 'Took too long'):
            self._fetch(f"{self.watched_url}/drip", timeout=1, max_bytes=100_000_000)
        self.assertLess(time.monotonic() - started, 4)

    def test_nobody_answers(self):
        with self.assertRaises(OtherUrlFetchFailed) as e:
            self._fetch('http://127.0.0.1:1/')
        self.assertFalse(e.exception.too_large)


if __name__ == '__main__':
    unittest.main()

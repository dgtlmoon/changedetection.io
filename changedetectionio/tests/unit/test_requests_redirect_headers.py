#!/usr/bin/env python3

"""The headers of a watch (Authorization, Cookie, an API key) were set up for the site of the watch's URL. When that
site redirects somewhere else, they do not go along.

The plain HTTP fetcher follows redirects by hand (each hop's address is checked), so the HTTP client's own
"drop Authorization on another host" never came into it.

Two servers on loopback stand in for the two sites: another port is another site.
"""

import http.server
import threading
import unittest
from unittest.mock import patch

WATCH_HEADERS = {
    'Authorization': 'Bearer the-watched-sites-token',
    'Cookie': 'session=the-watched-sites-session',
    'X-Api-Key': 'the-watched-sites-key',
    'X-Something-Of-Theirs': 'who-knows',
    'User-Agent': 'the-configured-agent',
    'Accept-Language': 'de',
}
SECRET_HEADERS = ('Authorization', 'Cookie', 'X-Api-Key', 'X-Something-Of-Theirs')


class _Site(http.server.BaseHTTPRequestHandler):
    """Records what it was sent. /to?<url> redirects there, anything else is a page."""

    def do_GET(self):
        self.server.seen.append((self.path, dict(self.headers)))
        if self.path.startswith('/to?'):
            self.send_response(302)
            self.send_header('Location', self.path[4:])
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        body = b'<html><body>landed</body></html>'
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TestRedirectHeaders(unittest.TestCase):

    def _site(self):
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Site)
        server.seen = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    def setUp(self):
        self.watched, self.watched_url = self._site()
        self.other, self.other_url = self._site()
        # The two sites are on loopback
        p = patch.dict('os.environ', {'ALLOW_IANA_RESTRICTED_ADDRESSES': 'true'})
        p.start()
        self.addCleanup(p.stop)

    def _fetch(self, url):
        from changedetectionio.content_fetchers.requests import fetcher
        f = fetcher()
        f._run_sync(url=url, timeout=5, request_headers=dict(WATCH_HEADERS), request_body=None, request_method='GET')
        return f.content

    def test_redirect_to_another_site_does_not_get_the_watchs_credentials(self):
        self.assertIn('landed', self._fetch(f"{self.watched_url}/to?{self.other_url}/landing"))

        # The watched site got them all
        _, first = self.watched.seen[0]
        for name in SECRET_HEADERS:
            self.assertEqual(first.get(name), WATCH_HEADERS[name])

        path, at_the_other = self.other.seen[0]
        self.assertEqual(path, '/landing')
        for name in SECRET_HEADERS:
            self.assertNotIn(name, at_the_other, f"{name} was sent to the site the watched one redirected to")
        # How to answer still goes along
        self.assertEqual(at_the_other.get('User-Agent'), 'the-configured-agent')
        self.assertEqual(at_the_other.get('Accept-Language'), 'de')

    def test_redirect_within_the_watched_site_keeps_them(self):
        self.assertIn('landed', self._fetch(f"{self.watched_url}/to?/landing"))
        path, second = self.watched.seen[1]
        self.assertEqual(path, '/landing')
        for name in WATCH_HEADERS:
            self.assertEqual(second.get(name), WATCH_HEADERS[name])

    def test_they_are_not_given_back_when_a_later_hop_returns(self):
        # watched -> other -> watched: whoever answers at "other" chose that last address
        self.assertIn('landed', self._fetch(f"{self.watched_url}/to?{self.other_url}/to?{self.watched_url}/landing"))
        path, last = self.watched.seen[-1]
        self.assertEqual(path, '/landing')
        for name in SECRET_HEADERS:
            self.assertNotIn(name, last)

    def test_which_headers_are_kept(self):
        from changedetectionio.content_fetchers.requests import headers_for_another_site
        self.assertEqual(headers_for_another_site({'AUTHORIZATION': 'x', 'cookie': 'x', 'Proxy-Authorization': 'x', 'user-agent': 'ua',
                                                   'Sec-CH-UA': 'b', 'Accept': '*/*'}),
                         {'user-agent': 'ua', 'Sec-CH-UA': 'b', 'Accept': '*/*'})
        self.assertEqual(headers_for_another_site(None), {})


if __name__ == '__main__':
    unittest.main()

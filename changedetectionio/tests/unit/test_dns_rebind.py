#!/usr/bin/env python3

"""DNS rebinding must not get around the private/reserved address limit (ALLOW_IANA_RESTRICTED_ADDRESSES=false).

# run from dir above changedetectionio/ dir
# python3 -m pytest changedetectionio/tests/unit/test_dns_rebind.py

A hostname check and the connection that follows it each do their own DNS lookup. Someone who controls
the DNS of a hostname answers the first lookup with a public address (the check passes) and the next
one with 127.0.0.1 / 169.254.169.254 / a LAN address (the connection goes there). The reply then lands
in a snapshot the same person can read.

So these tests don't ask "is this URL refused?", they ask "was a restricted address ever connected to?".
The DNS here is faked to behave exactly like that, and the "internal service" is a throwaway HTTP server
on loopback - no real network is touched.
"""

import _socket
import http.server
import os
import socket
import threading
import unittest
from unittest.mock import patch

PUBLIC_ADDRESS = '93.184.216.34'
REBIND_HOSTNAME = 'rebind.example'
# Always resolves to PUBLIC_ADDRESS, and connections to that address land on the test's own redirecting server
PUBLIC_HOSTNAME = 'public.example'
INTERNAL_SECRET = 'internal-only-secret-content'

# tests/conftest.py opts the functional suite in to private addresses, the locked-down default has to be re-asserted.
# No retries: a refused connection should fail the fetch straight away, not after the backoff.
LOCKED_DOWN = {'ALLOW_IANA_RESTRICTED_ADDRESSES': 'false', 'REQUESTS_RETRY_MAX_COUNT': '0'}


class _InternalService(http.server.BaseHTTPRequestHandler):
    """Stands in for something on the internal network that must never be reachable."""
    hits = []

    def _reply(self):
        _InternalService.hits.append(f"{self.command} {self.path}")
        length = int(self.headers.get('Content-Length') or 0)
        if length:
            self.rfile.read(length)
        body = INTERNAL_SECRET.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _reply

    def log_message(self, *args):
        pass


class _RedirectingPublicService(http.server.BaseHTTPRequestHandler):
    """Stands in for a public host that answers everything with a redirect to wherever the test says."""
    status = 302
    location = ''

    def _reply(self):
        length = int(self.headers.get('Content-Length') or 0)
        if length:
            self.rfile.read(length)
        self.send_response(_RedirectingPublicService.status)
        self.send_header('Location', _RedirectingPublicService.location)
        self.send_header('Content-Length', '0')
        self.end_headers()

    do_GET = do_POST = _reply

    def log_message(self, *args):
        pass


class _RebindingDNS:
    """The system resolver for a hostname whose owner is rebinding it: public on the first lookup, loopback ever after.

    Stands in for _socket.getaddrinfo (what socket.getaddrinfo calls), underneath anything the app does with the answer."""

    def __init__(self):
        self.lookups = 0
        self._real = _socket.getaddrinfo

    def __call__(self, host, port, *args, **kwargs):
        if host == PUBLIC_HOSTNAME:
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', (PUBLIC_ADDRESS, port or 0))]
        if host != REBIND_HOSTNAME:
            return self._real(host, port, *args, **kwargs)
        self.lookups += 1
        address = PUBLIC_ADDRESS if self.lookups == 1 else '127.0.0.1'
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', (address, port or 0))]


class TestDNSRebind(unittest.TestCase):

    def setUp(self):
        _InternalService.hits = []
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _InternalService)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

        self.public_server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _RedirectingPublicService)
        self.public_port = self.public_server.server_address[1]
        threading.Thread(target=self.public_server.serve_forever, daemon=True).start()
        self.addCleanup(self.public_server.server_close)
        self.addCleanup(self.public_server.shutdown)

        self.dns = _RebindingDNS()
        self.connected_to = []

        real_connect = socket.socket.connect
        test = self

        def recording_connect(sock, address):
            test.connected_to.append(address[0])
            if address[0] == PUBLIC_ADDRESS and address[1] == test.public_port:
                # The "public" host of the redirect tests
                return real_connect(sock, ('127.0.0.1', test.public_port))
            # Nothing here may leave the machine, whichever way a fix chooses to connect
            if address[0] != '127.0.0.1':
                raise ConnectionRefusedError(f"test refuses real network connection to {address[0]}")
            return real_connect(sock, address)

        for p in (patch.dict('os.environ', LOCKED_DOWN),
                  patch('_socket.getaddrinfo', self.dns),
                  patch.object(socket.socket, 'connect', recording_connect)):
            p.start()
            self.addCleanup(p.stop)
        # An operator's own proxy would do the resolving instead, that is a different case
        for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY', 'all_proxy'):
            os.environ.pop(name, None)

    def assertInternalServiceNeverReached(self):
        self.assertGreater(self.dns.lookups, 0, "the rebinding hostname was never looked up, this test proved nothing")
        self.assertNotIn('127.0.0.1', self.connected_to,
                         f"connected to a restricted address after {self.dns.lookups} DNS lookups, "
                         f"the hostname check and the connection did not use the same DNS answer")
        self.assertEqual(_InternalService.hits, [], "the internal service received a request")

    def test_requests_fetcher_does_not_follow_a_rebound_hostname(self):
        from changedetectionio.content_fetchers.requests import fetcher

        f = fetcher()
        fetched = None
        try:
            f._run_sync(url=f"http://{REBIND_HOSTNAME}:{self.port}/latest/meta-data/",
                        timeout=5,
                        request_headers={},
                        request_body=None,
                        request_method='GET')
            fetched = f.content
        except Exception:
            # Refusing, or failing to connect, is the right outcome
            pass

        self.assertInternalServiceNeverReached()
        self.assertNotEqual(fetched, INTERNAL_SECRET, "the internal reply became the fetched content")

    def _fetch_through_proxy(self, added_in_settings, proxy_host=REBIND_HOSTNAME):
        from changedetectionio.content_fetchers.requests import fetcher

        f = fetcher(proxy_override=f"http://{proxy_host}:{self.port}")
        f.proxy_may_be_private = not added_in_settings
        try:
            f._run_sync(url=f"http://{PUBLIC_HOSTNAME}/admin/config", timeout=5, request_headers={},
                        request_body=None, request_method='GET')
            return f.content
        except Exception as e:
            self.fetch_error = str(e)
            return None

    def test_proxy_added_in_settings_is_not_followed_to_a_rebound_hostname(self):
        from changedetectionio.validate_url import is_settings_proxy_url_allowed

        # Public when it is saved and when the check starts..
        self.assertTrue(is_settings_proxy_url_allowed(f"http://{REBIND_HOSTNAME}:{self.port}")[0])
        # ..and the internal web server when it is connected to, which would answer the "proxy" request itself
        fetched = self._fetch_through_proxy(added_in_settings=True)

        self.assertInternalServiceNeverReached()
        self.assertNotEqual(fetched, INTERNAL_SECRET, "the internal reply became the fetched content")
        # What the watch then says is what to do about it, nothing else (no address, no connection error text)
        self.assertEqual(self.fetch_error,
                         "This proxy is at a private or reserved address, which is not allowed. "
                         "Set ALLOW_PROXIES_IANA_PRIVATE=true to allow it (or ALLOW_IANA_RESTRICTED_ADDRESSES=true, "
                         "which allows it for everything), or add its hostname or address to ALLOW_IANA_PRIVATE_HOSTS, and restart.")

    def test_proxy_added_in_settings_may_be_private_when_that_is_allowed(self):
        from changedetectionio.processors.base import difference_detection_processor
        from changedetectionio.validate_url import settings_proxies_may_be_private

        self.assertFalse(settings_proxies_may_be_private())
        for allowed_by in ('ALLOW_PROXIES_IANA_PRIVATE', 'ALLOW_IANA_RESTRICTED_ADDRESSES'):
            with patch.dict('os.environ', {allowed_by: 'true'}):
                self.assertTrue(settings_proxies_may_be_private(), allowed_by)
        # Only the proxies: the browsers and the watches keep the limit
        with patch.dict('os.environ', {'ALLOW_PROXIES_IANA_PRIVATE': 'true'}):
            from changedetectionio.validate_url import is_fetch_url_allowed, is_settings_browser_url_allowed
            self.assertFalse(is_settings_browser_url_allowed('ws://127.0.0.1:3000')[0])
            self.assertFalse(is_fetch_url_allowed('http://127.0.0.1/')[0])

    def test_private_hosts_list_is_not_a_way_around_for_other_hostnames(self):
        from changedetectionio.restricted_address_guard import RestrictedAddressRefused, pin_to_checked_address
        from changedetectionio.validate_url import is_fetch_url_allowed, is_private_hostname

        # Rebound already: every lookup from here on is the internal address
        self.dns.lookups = 1
        with patch.dict('os.environ', {'ALLOW_IANA_PRIVATE_HOSTS': 'ha-notify,*.lan,192.168.1.0/24'}):
            self._fetch_through_proxy(added_in_settings=True)
            self.assertInternalServiceNeverReached()
            with self.assertRaises(RestrictedAddressRefused):
                pin_to_checked_address(f"ws://{REBIND_HOSTNAME}:3000")

        # The address is listed: whichever hostname resolves to it, also where it is connected to
        with patch.dict('os.environ', {'ALLOW_IANA_PRIVATE_HOSTS': '127.0.0.1'}):
            self.assertTrue(is_fetch_url_allowed(f'http://127.0.0.1:{self.port}/')[0])
            self.assertEqual(self._fetch_through_proxy(added_in_settings=True), INTERNAL_SECRET)
            self.assertEqual(pin_to_checked_address(f"ws://{REBIND_HOSTNAME}:3000"), "ws://127.0.0.1:3000")
            # Only asking whether it is local (for a longer timeout) is not about what is allowed
            self.assertTrue(is_private_hostname('127.0.0.1', classify_only=True))

        # A hostname is listed: this one
        with patch.dict('os.environ', {'ALLOW_IANA_PRIVATE_HOSTS': REBIND_HOSTNAME}):
            self.assertEqual(self._fetch_through_proxy(added_in_settings=True), INTERNAL_SECRET)
            self.assertFalse(is_fetch_url_allowed(f'http://localhost:{self.port}/')[0])

        # A hostname with several addresses: each private one has to be listed
        both = [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('::1', 0, 0, 0)),
                (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('127.0.0.1', 0))]
        with patch('_socket.getaddrinfo', return_value=both):
            for entries, allowed in (('127.0.0.1', False), ('127.0.0.1,::1', True), ('localhost', True)):
                with patch.dict('os.environ', {'ALLOW_IANA_PRIVATE_HOSTS': entries}):
                    self.assertIs(is_fetch_url_allowed('http://localhost/')[0], allowed, entries)

    def test_private_hosts_list_entries(self):
        from changedetectionio.validate_url import is_private_host_allowed
        import ipaddress

        for entries, hostname, address, expected in (
                ('ha-notify, other-host', 'ha-notify', '172.18.0.4', True),
                ('ha-notify, other-host', 'OTHER-host.', '172.18.0.4', True),
                ('ha-notify', 'xha-notify', '172.18.0.4', False),
                ('ha-notify', 'ha-notify.example.com', '172.18.0.4', False),
                ('*.lan', 'nas.lan', '10.0.0.4', True),
                ('*.lan', 'mail.home.lan', '10.0.0.4', True),
                ('*.lan', 'lan', '10.0.0.4', False),
                ('*.lan', 'evil-lan', '10.0.0.4', False),
                ('*.lan', 'nas.lan.example.com', '10.0.0.4', False),
                ('nas*', 'nas1', '10.0.0.4', True),
                ('nas*', 'nas.example.com', '10.0.0.4', False),
                ('my.nas', 'myxnas', '10.0.0.4', False),
                ('192.168.1.0/24', 'anything.example', '192.168.1.77', True),
                ('192.168.1.0/24', 'anything.example', '192.168.2.77', False),
                ('192.168.1.5', '192.168.1.5', '192.168.1.5', True),
                ('192.168.1.5', '192.168.1.6', '192.168.1.6', False),
                ('192.168.1.5', 'nas', '::ffff:192.168.1.5', True),
                ('192.168.*', 'nas', '192.168.2.5', True),
                ('192.168.1.*', '192.168.1.5', '192.168.1.5', True),
                # Not as a pattern for a hostname
                ('192.168.1.*', '192.168.1.example', '127.0.0.1', False),
                ('fd00::/8', 'nas', 'fd12::1', True),
                ('[::1]', 'localhost', '::1', True),
                # Cloud metadata: not for a hostname, only when the address itself is listed
                ('*.example.com', 'm.example.com', '169.254.169.254', False),
                ('*.example.com', 'm.example.com', '::ffff:169.254.169.254', False),
                ('169.254.169.254', 'm.example.com', '169.254.169.254', True),
                # Not an entry: nothing is allowed by it
                ('', 'nas', '10.0.0.4', False),
                (' , ,', '', '10.0.0.4', False),
                ('*', 'nas', '10.0.0.4', False),
                ('*.*', '10.0.0.4', '10.0.0.4', False),
                ('true', 'nas', '10.0.0.4', False),
                ('nas:8080', 'nas', '10.0.0.4', False),
                ('http://nas', 'nas', '10.0.0.4', False),
                ('10.0', '10.0.0.4', '10.0.0.4', False),
                # One that is not doesn't take the others with it
                ('nas:8080,10.0.0.4', 'nas', '10.0.0.4', True)):
            with self.subTest(entries=entries, hostname=hostname, address=address), \
                    patch.dict('os.environ', {'ALLOW_IANA_PRIVATE_HOSTS': entries}):
                self.assertIs(is_private_host_allowed(hostname, ipaddress.ip_address(address)), expected)

    def test_operators_own_proxy_may_be_private(self):
        # proxies.json: not "added in settings", so it is used wherever it is
        self.assertEqual(self._fetch_through_proxy(added_in_settings=False, proxy_host='127.0.0.1'), INTERNAL_SECRET)

    def test_what_a_browser_connects_to_is_given_as_the_checked_address(self):
        """A browser looks its proxy up itself, and a browser driver the browser it connects to: they get the
        address that was checked instead of a hostname that can answer differently the next time."""
        from types import SimpleNamespace
        from changedetectionio.processors.base import difference_detection_processor
        from changedetectionio.restricted_address_guard import RestrictedAddressRefused, pin_to_checked_address

        checked = difference_detection_processor.settings_endpoints_checked
        proxy_url = f"http://customer-x:p%40ss:word@{PUBLIC_HOSTNAME}:7777"
        browser_url = f"ws://{PUBLIC_HOSTNAME}:3000/?token=abc&stealth=1"
        datastore = SimpleNamespace(proxy_list={
            'ui-0mine': {'label': 'mine', 'url': proxy_url, 'from_settings': True},
            'operators-own': {'label': 'own', 'url': proxy_url},
            'ui-1tls': {'label': 'tls', 'url': f"https://u:p@{PUBLIC_HOSTNAME}:8443", 'from_settings': True},
            'ui-2rebind': {'label': 'rebind', 'url': f"socks5://u:p@{REBIND_HOSTNAME}:1080", 'from_settings': True},
        })

        # Only the hostname changes, the username and password are as they were written
        self.assertEqual(checked(datastore, 'ui-0mine', browser_url),
                         (None, f"http://customer-x:p%40ss:word@{PUBLIC_ADDRESS}:7777",
                          f"ws://{PUBLIC_ADDRESS}:3000/?token=abc&stealth=1"))
        # The operator's own (proxies.json) is left as it is
        self.assertEqual(checked(datastore, 'operators-own', None), (None, proxy_url, None))
        # TLS to the proxy / browser: its certificate is for the hostname, that is what protects these
        self.assertEqual(checked(datastore, 'ui-1tls', f"wss://{PUBLIC_HOSTNAME}/x"),
                         (None, f"https://u:p@{PUBLIC_HOSTNAME}:8443", f"wss://{PUBLIC_HOSTNAME}/x"))
        # Allowed to be private: nothing to pin
        with patch.dict('os.environ', {'ALLOW_PROXIES_IANA_PRIVATE': 'true'}):
            self.assertEqual(checked(datastore, 'ui-0mine', None), (None, proxy_url, None))

        # Public for the check, the internal address right after: refused, never handed to the browser
        refusal, handed_proxy, _ = checked(datastore, 'ui-2rebind', None)
        self.assertIn('The proxy "rebind" (added in Settings) is at a private or reserved address', refusal)
        self.assertIsNone(handed_proxy)
        self.assertGreaterEqual(self.dns.lookups, 2)
        with self.assertRaises(RestrictedAddressRefused):
            pin_to_checked_address(f"ws://{REBIND_HOSTNAME}:3000")

    def test_notification_does_not_follow_a_rebound_hostname(self):
        from apprise.utils.parse import parse_url as apprise_parse_url
        from changedetectionio.notification.apprise_plugin.custom_handlers import apprise_http_custom_handler

        url = f"post://{REBIND_HOSTNAME}:{self.port}/webhook"
        meta = apprise_parse_url(url, default_schema='post', verify_host=False, simple=True)
        meta['url'] = url
        meta['schema'] = 'post'

        try:
            apprise_http_custom_handler(body="test body", title="test title", notify_type="info", meta=meta)
        except Exception:
            pass

        self.assertInternalServiceNeverReached()

    def test_notification_does_not_follow_a_redirect_to_a_restricted_address(self):
        """A public host passes the check, then redirects to an internal one. No DNS tricks needed for this one."""
        from apprise.utils.parse import parse_url as apprise_parse_url
        from changedetectionio.notification.apprise_plugin.custom_handlers import apprise_http_custom_handler

        url = f"post://{PUBLIC_HOSTNAME}:{self.public_port}/webhook"
        meta = apprise_parse_url(url, default_schema='post', verify_host=False, simple=True)
        meta['url'] = url
        meta['schema'] = 'post'

        # 302 is followed as a GET, 307 repeats the POST with its body
        for status in (302, 307):
            for target in (f"http://127.0.0.1:{self.port}/internal",       # an address
                           f"http://localhost:{self.port}/internal",       # a name for one
                           f"http://[::ffff:127.0.0.1]:{self.port}/internal"):
                with self.subTest(status=status, target=target):
                    _RedirectingPublicService.status = status
                    _RedirectingPublicService.location = target
                    _InternalService.hits = []
                    self.connected_to.clear()
                    try:
                        apprise_http_custom_handler(body="test body", title="test title", notify_type="info", meta=meta)
                    except Exception:
                        pass

                    self.assertIn(PUBLIC_ADDRESS, self.connected_to, "the public host was never contacted, this proved nothing")
                    self.assertEqual(_InternalService.hits, [], "the redirect was followed to the internal service")
                    self.assertEqual([a for a in self.connected_to if a != PUBLIC_ADDRESS], [],
                                     "a connection was made to a restricted address")

    def test_llm_model_list_does_not_follow_a_rebound_api_base(self):
        from changedetectionio.llm.model_list import list_models
        from changedetectionio.validate_url import is_llm_api_base_safe

        api_base = f"http://{REBIND_HOSTNAME}:{self.port}/v1"
        # As the settings page does it: the check first (it gets the public answer), then the request
        ok, reason = is_llm_api_base_safe(api_base)
        self.assertTrue(ok, reason)
        try:
            list_models('openai_compatible', api_key='not-a-real-key', api_base=api_base, timeout=5)
        except Exception:
            pass

        self.assertInternalServiceNeverReached()

    def test_llm_completion_does_not_follow_a_rebound_api_base(self):
        from changedetectionio.llm import client
        from changedetectionio.validate_url import is_llm_api_base_safe

        api_base = f"http://{REBIND_HOSTNAME}:{self.port}/v1"
        ok, reason = is_llm_api_base_safe(api_base)
        self.assertTrue(ok, reason)
        try:
            with patch.object(client, 'DEFAULT_RETRIES', 1):
                client.completion(model='openai/some-model', messages=[{'role': 'user', 'content': 'hello'}],
                                  api_key='not-a-real-key', api_base=api_base, timeout=5)
        except Exception:
            pass

        self.assertInternalServiceNeverReached()

    def test_llm_endpoint_from_the_environment_may_be_private(self):
        """LLM_API_BASE is the operator's own setting, a local model server there has to keep working
        without ALLOW_IANA_RESTRICTED_ADDRESSES (it was never checked, it must not start being refused)."""
        from changedetectionio.llm import client
        from changedetectionio.llm.model_list import list_models

        api_base = f"http://127.0.0.1:{self.port}/v1"
        with patch.dict('os.environ', {'LLM_API_BASE': api_base}):
            try:
                list_models('openai_compatible', api_key='not-a-real-key', api_base=api_base, timeout=5)
            except Exception:
                pass
            self.assertEqual(_InternalService.hits, ['GET /v1/models'], "the model list request did not reach the operator's own server")

            _InternalService.hits = []
            try:
                with patch.object(client, 'DEFAULT_RETRIES', 1):
                    client.completion(model='openai/some-model', messages=[{'role': 'user', 'content': 'hello'}],
                                      api_key='not-a-real-key', api_base=api_base, timeout=5)
            except Exception:
                pass
            self.assertTrue(_InternalService.hits, "the completion request did not reach the operator's own server")


class TestRestrictedAddressGuard(unittest.TestCase):
    """The scope itself. IP literals only, so no DNS is involved."""

    def test_does_nothing_outside_a_scope(self):
        with patch.dict('os.environ', LOCKED_DOWN):
            self.assertTrue(socket.getaddrinfo('127.0.0.1', 80))

    def test_refuses_restricted_addresses_inside_a_scope(self):
        from changedetectionio.restricted_address_guard import refuse_restricted_addresses, RestrictedAddressRefused
        with patch.dict('os.environ', LOCKED_DOWN), refuse_restricted_addresses():
            for address in ('127.0.0.1', '169.254.169.254', '10.0.0.1', '100.64.0.1', '::1', '::ffff:127.0.0.1'):
                with self.subTest(address=address):
                    with self.assertRaises(RestrictedAddressRefused) as raised:
                        socket.getaddrinfo(address, 80)
                    self.assertIn('ALLOW_IANA_RESTRICTED_ADDRESSES', str(raised.exception))
            self.assertTrue(socket.getaddrinfo('93.184.216.34', 80), "a public address was refused")
        # ..and it is over when the scope is
        self.assertTrue(socket.getaddrinfo('127.0.0.1', 80))

    def test_scope_does_not_reach_other_threads(self):
        """A connection to the operator's own browser or proxy in another worker must not be caught up in it."""
        from changedetectionio.restricted_address_guard import refuse_restricted_addresses
        seen = []
        with patch.dict('os.environ', LOCKED_DOWN), refuse_restricted_addresses():
            t = threading.Thread(target=lambda: seen.append(socket.getaddrinfo('127.0.0.1', 80)))
            t.start()
            t.join()
        self.assertTrue(seen and seen[0], "another thread could not resolve a private address")

    def test_hostname_check_inside_a_scope_still_says_private(self):
        """is_private_hostname() reads a failed lookup as "can't tell, allow". Refused by the scope is not that."""
        from changedetectionio.restricted_address_guard import refuse_restricted_addresses
        from changedetectionio.validate_url import is_private_hostname, is_url_private_or_parser_confused
        with patch.dict('os.environ', LOCKED_DOWN), refuse_restricted_addresses():
            self.assertTrue(is_private_hostname('127.0.0.1'))
            self.assertTrue(is_url_private_or_parser_confused('http://169.254.169.254/latest/meta-data/'))
            self.assertFalse(is_private_hostname('93.184.216.34'))

    def test_scope_keeps_what_it_refused(self):
        """A client library usually swallows the error and logs "could not connect", the caller asks the scope why."""
        from changedetectionio.restricted_address_guard import refuse_restricted_addresses
        with patch.dict('os.environ', LOCKED_DOWN):
            with refuse_restricted_addresses() as guard:
                socket.getaddrinfo('93.184.216.34', 80)
                self.assertEqual(guard.refused, [])
                # A scope inside it (our own notification handlers have one) reports to the outer one too
                with refuse_restricted_addresses() as inner:
                    try:
                        socket.getaddrinfo('169.254.169.254', 80)
                    except OSError:
                        pass
                self.assertEqual(len(inner.refused), 1)
            self.assertEqual([(str(r.address), r.why) for r in guard.refused], [('169.254.169.254', 'private')])

        with patch.dict('os.environ', {'ALLOW_IANA_RESTRICTED_ADDRESSES': 'true'}), refuse_restricted_addresses() as guard:
            socket.getaddrinfo('127.0.0.1', 80)
            self.assertEqual(guard.refused, [])

    def test_operator_opt_in_turns_it_off(self):
        from changedetectionio.restricted_address_guard import refuse_restricted_addresses
        with patch.dict('os.environ', {'ALLOW_IANA_RESTRICTED_ADDRESSES': 'true'}), refuse_restricted_addresses():
            self.assertTrue(socket.getaddrinfo('127.0.0.1', 80))

    def test_operator_proxy_may_be_private(self):
        from changedetectionio.restricted_address_guard import refuse_restricted_addresses, RestrictedAddressRefused
        env = dict(LOCKED_DOWN, HTTP_PROXY='http://127.0.0.1:3128')
        with patch.dict('os.environ', env), refuse_restricted_addresses(exempt_urls=['socks5://user:pass@10.0.0.1:1080']):
            self.assertTrue(socket.getaddrinfo('127.0.0.1', 3128))
            self.assertTrue(socket.getaddrinfo('10.0.0.1', 1080))
            with self.assertRaises(RestrictedAddressRefused):
                socket.getaddrinfo('192.168.1.1', 80)


if __name__ == '__main__':
    unittest.main()

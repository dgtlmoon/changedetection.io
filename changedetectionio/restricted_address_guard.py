"""
Refuses connections to private/reserved (IANA restricted) addresses at the moment a hostname is resolved.

A check of the URL before the connection is not enough: the check and the connection each do their own DNS
lookup, so whoever controls a hostname's DNS answers the first with a public address and the next with
127.0.0.1 / 169.254.169.254 / a LAN address (DNS rebinding). The same goes for a redirect to such an address.

Here the answer of the lookup that the connection itself uses is the one that is checked: socket.getaddrinfo()
is wrapped, and inside refuse_restricted_addresses() an answer with a restricted address raises instead of
being returned. The hostname is left alone (TLS SNI, certificate check and Host header all still use it).

    with refuse_restricted_addresses():
        requests.get(url)

Only the code inside the scope is affected, and only in its own thread/task (a contextvar), so connections to
what the operator set up (a browser, a proxy) in other threads carry on as before.
ALLOW_IANA_RESTRICTED_ADDRESSES=true makes the scope do nothing.
"""
import contextlib
import contextvars
import ipaddress
import os
import socket
from urllib.parse import urlparse

from loguru import logger

from changedetectionio.strtobool import strtobool
from changedetectionio.validate_url import is_special_purpose_ip, _is_unreachable_link_local

# None: no scope active. Otherwise the hostnames that may still resolve to a restricted address.
_exempt_hosts = contextvars.ContextVar('restricted_address_guard_exempt_hosts', default=None)

_PROXY_ENV_NAMES = ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy')


class RestrictedAddressRefused(socket.gaierror):
    """A hostname resolved to a private/reserved address inside refuse_restricted_addresses().

    A gaierror so that HTTP/SMTP/etc clients treat it as the failed name lookup that it is."""

    def __init__(self, hostname, address, why):
        self.hostname = hostname
        self.address = address
        super().__init__(
            socket.EAI_FAIL,
            f"'{hostname}' resolves to {address} which is {why}, refused. "
            f"Set ALLOW_IANA_RESTRICTED_ADDRESSES=true to allow."
        )


def refusal_in(exception):
    """The RestrictedAddressRefused that an exception of an HTTP client came from, or None. They wrap it several
    deep (cause, context, .reason, args), which leaves the reader of the error with a wall of text."""
    seen, todo = set(), [exception]
    while todo and len(seen) < 50:
        e = todo.pop()
        if not isinstance(e, BaseException) or id(e) in seen:
            continue
        if isinstance(e, RestrictedAddressRefused):
            return e
        seen.add(id(e))
        todo += [e.__cause__, e.__context__, getattr(e, 'reason', None), *getattr(e, 'args', ())]
    return None


def _hostname_of(url):
    try:
        return (urlparse(url).hostname or '').lower()
    except ValueError:
        return ''


def _operator_proxy_hosts():
    # A proxy from the environment is the operator's own, and is very often on the private network
    return {h for h in (_hostname_of(os.getenv(name, '')) for name in _PROXY_ENV_NAMES) if h}


@contextlib.contextmanager
def refuse_restricted_addresses(exempt_urls=()):
    """Inside this, resolving a hostname (or IP literal) to a private/reserved address raises RestrictedAddressRefused.

    exempt_urls: URLs whose hostname the operator chose and so may be private, for example a proxy that
    the connection goes through. Proxies from the environment (HTTP_PROXY etc) are always exempt.
    """
    if strtobool(os.getenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')):
        yield
        return

    exempt = _operator_proxy_hosts() | {h for h in (_hostname_of(u) for u in exempt_urls) if h}
    token = _exempt_hosts.set(frozenset(exempt))
    try:
        yield
    finally:
        _exempt_hosts.reset(token)


def pin_to_checked_address(url):
    """url with its hostname replaced by an address that was looked up and checked here, for a connection that
    something else makes (a browser to its proxy, a browser driver to its browser) and so does its own lookup of.
    With the address in the URL there is no second lookup that could answer differently.

    Raises RestrictedAddressRefused when the hostname resolves to a private/reserved address.

    Returned as it is when:
    - private addresses are allowed (ALLOW_IANA_RESTRICTED_ADDRESSES=true)
    - it is https:// or wss://: the certificate is checked against the hostname, which the address would fail,
      and which something on the private network fails for a hostname that is not its own
    - it already is an address
    """
    from urllib.parse import urlsplit, urlunsplit

    if strtobool(os.getenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')):
        return url
    parts = urlsplit(url)
    hostname = parts.hostname
    if not hostname or parts.scheme.lower() in ('https', 'wss'):
        return url

    with refuse_restricted_addresses():
        answers = socket.getaddrinfo(hostname, parts.port or 0, type=socket.SOCK_STREAM)
    try:
        ipaddress.ip_address(hostname.split('%')[0])
        return url
    except ValueError:
        pass
    if not answers:
        raise socket.gaierror(socket.EAI_NONAME, f"'{hostname}' has no address")

    # IPv4 when there is one, what connects with this is often in a container without IPv6
    family, _type, _proto, _canon, sockaddr = sorted(answers, key=lambda a: a[0] != socket.AF_INET)[0]
    address = f"[{sockaddr[0]}]" if family == socket.AF_INET6 else sockaddr[0]
    # user:password@ kept exactly as it was written
    userinfo, at, _hostport = parts.netloc.rpartition('@')
    netloc = f"{userinfo}{at}{address}" + (f":{parts.port}" if parts.port else '')
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


_unguarded_getaddrinfo = socket.getaddrinfo


def _guarded_getaddrinfo(host, port, *args, **kwargs):
    answers = _unguarded_getaddrinfo(host, port, *args, **kwargs)

    exempt = _exempt_hosts.get()
    if exempt is None or host is None:
        return answers

    hostname = host.decode('ascii', 'replace') if isinstance(host, bytes) else str(host)
    if hostname.lower() in exempt:
        return answers

    # Same rules as validate_url.is_private_hostname(): one restricted record refuses the hostname, apart from
    # a link-local AAAA record that nothing can connect to, which is only dropped.
    allowed = []
    dead_link_local = []
    for answer in answers:
        family, sockaddr = answer[0], answer[4]
        try:
            ip = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            raise RestrictedAddressRefused(hostname, sockaddr[0], 'not an address that could be checked')
        blocked, why = is_special_purpose_ip(ip)
        if not blocked:
            allowed.append(answer)
        elif _is_unreachable_link_local(family, ip, sockaddr):
            dead_link_local.append(ip)
        else:
            logger.warning(f"Hostname '{hostname}' resolves to {ip} which is {why} — connection refused.")
            raise RestrictedAddressRefused(hostname, ip, why)

    if dead_link_local and not allowed:
        raise RestrictedAddressRefused(hostname, dead_link_local[0], 'link-local')

    return allowed


# Everything that connects by name goes through socket.getaddrinfo by attribute (urllib3, smtplib and friends via
# socket.create_connection, asyncio), so replacing it once here covers them all. Outside a scope it only passes through.
socket.getaddrinfo = _guarded_getaddrinfo

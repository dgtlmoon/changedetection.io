import functools
import ipaddress
import os
import re
import socket
import sys
from loguru import logger
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode, quote, unquote


def normalize_url_encoding(url):
    """
    Safely encode a URL's query parameters, regardless of whether they're already encoded.

    Why this is necessary:
    URLs can arrive in various states - some with already encoded query parameters (%20 for spaces),
    some with unencoded parameters (literal spaces), or a mix of both. The validators.url() function
    requires proper encoding, but simply encoding an already-encoded URL would double-encode it
    (e.g., %20 would become %2520).

    This function solves the problem by:
    1. Parsing the URL to extract query parameters
    2. parse_qsl() automatically decodes parameters if they're encoded
    3. urlencode() re-encodes them properly
    4. Returns a consistently encoded URL that will pass validation

    Example:
    - Input:  "http://example.com/test?time=2025-10-28 09:19"  (space not encoded)
    - Output: "http://example.com/test?time=2025-10-28+09%3A19" (properly encoded)

    - Input:  "http://example.com/test?time=2025-10-28%2009:19" (already encoded)
    - Output: "http://example.com/test?time=2025-10-28+09%3A19" (properly encoded)

    Returns a properly encoded URL string.
    """
    try:
        # Parse the URL into components (scheme, netloc, path, params, query, fragment)
        parsed = urlparse(url)

        # Parse query string - this automatically decodes it if encoded
        # parse_qsl handles both encoded and unencoded query strings gracefully
        query_params = parse_qsl(parsed.query, keep_blank_values=True)

        # Re-encode the query string properly using standard URL encoding
        encoded_query = urlencode(query_params, safe='')

        # Fragments need the same treatment - browsers accept characters there that
        # RFC 3986 does not (e.g. '|' in "...w-4#int=S:PFreco|PF|48966", see issue #4209)
        # and validators.url() would reject them. unquote() first so an already-encoded
        # fragment isn't double-encoded, then re-quote keeping every character that
        # RFC 3986 allows in a fragment (pchar / "/" / "?") intact.
        encoded_fragment = quote(unquote(parsed.fragment), safe="/?:@!$&'()*+,;=")

        # Reconstruct the URL with properly encoded query string
        normalized = urlunparse((
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            encoded_query,  # Use the re-encoded query
            encoded_fragment  # Use the re-encoded fragment
        ))

        return normalized
    except Exception as e:
        # If parsing fails for any reason, return original URL
        logger.debug(f"URL normalization failed for '{url}': {e}")
        return url


# Address blocks that are NOT globally reachable but which Python's ipaddress flags
# (is_private / is_loopback / is_link_local / is_reserved) do not report — so relying on
# those four alone leaves them fetchable. Each entry states what it is and why it matters:
#
#   100.64.0.0/10   RFC 6598 Carrier-Grade NAT "shared address space". Not private per
#                   ipaddress, yet it is exactly where an ISP/cloud tenant's other
#                   customers, CPE admin panels and CGNAT gateways live. This is the
#                   incomplete-remediation gap reported in GHSA-gwph-fp79-379w.
#   192.88.99.0/24  RFC 7526 deprecated 6to4 relay anycast.
#   224.0.0.0/4     IPv4 multicast (includes 224.0.0.1 all-hosts).
#   ff00::/8        IPv6 multicast (includes ff02::1 link-local all-nodes).
#   3fff::/20       RFC 9637 documentation range; unknown to older Python releases.
#   fec0::/10       RFC 3879 deprecated IPv6 site-local. Out of the IANA special-purpose registry, so
#                   is_global says True, but networks that still use it use it as private space.
#
# Kept as an explicit, documented list rather than leaning only on `not ip.is_global`
# because the meaning of is_global has shifted between Python releases; the is_global
# check below is a belt-and-braces catch-all on top of these, never a replacement.
_NON_GLOBAL_EXTRA_NETWORKS = tuple(
    ipaddress.ip_network(n) for n in (
        '100.64.0.0/10',
        '192.88.99.0/24',
        '224.0.0.0/4',
        'ff00::/8',
        '3fff::/20',
        'fec0::/10',
    )
)


def is_special_purpose_ip(ip):
    """Return (blocked: bool, why: str) for a single resolved IP address.

    THE one place that decides "is this address off-limits to the fetcher?". Everything
    that resolves a hostname must funnel through here so a newly-discovered range is
    added once, not once per call site.

    IPv6 addresses that embed an IPv4 address (IPv4-mapped, 6to4, Teredo) are unwrapped
    and re-checked, so e.g. ::ffff:100.64.0.1 cannot smuggle a blocked v4 address past a
    v6-only classification.
    """
    if isinstance(ip, str):
        ip = ipaddress.ip_address(ip)

    if ip.is_private:
        return True, 'private'
    if ip.is_loopback:
        return True, 'loopback'
    if ip.is_link_local:
        return True, 'link-local'
    if ip.is_reserved:
        return True, 'reserved'
    if ip.is_multicast:
        return True, 'multicast'
    if ip.is_unspecified:
        return True, 'unspecified'

    for net in _NON_GLOBAL_EXTRA_NETWORKS:
        if ip.version == net.version and ip in net:
            return True, f'in non-globally-reachable range {net}'

    # Catch-all for ranges this Python release knows are not globally reachable but which
    # none of the flags above expose (100.64.0.0/10 is such a case on CPython 3.12).
    if not ip.is_global:
        return True, 'not globally reachable'

    # An IPv6 address carrying an IPv4 payload is only as safe as that payload.
    for embedded in (getattr(ip, 'ipv4_mapped', None), getattr(ip, 'sixtofour', None), getattr(ip, 'teredo', None)):
        if embedded is None:
            continue
        # .teredo returns a (server, client) tuple; the others return a single address.
        for candidate in (embedded if isinstance(embedded, tuple) else (embedded,)):
            blocked, why = is_special_purpose_ip(candidate)
            if blocked:
                return True, f'embeds IPv4 address {candidate} ({why})'

    return False, ''


class _PrivateHosts:
    """The parsed list of ALLOW_IANA_PRIVATE_HOSTS, comma separated:

      ha-notify        this hostname, whichever private address it resolves to
      *.lan            every name under .lan. Elsewhere a * stays within its part of the name: nas* is "nas1"
                       and not "nas.example.com"
      192.168.1.5, 192.168.1.*, 192.168.1.0/24, fd00::/8
                       these addresses, whichever hostname resolves to them

    An entry that is none of these allows nothing, and is logged.
    """

    def __init__(self, value):
        self._hostnames = []
        self._networks = []
        for entry in filter(None, (e.strip().lower() for e in value.split(','))):
            if not self._add(entry):
                logger.warning(f"ALLOW_IANA_PRIVATE_HOSTS: '{entry}' is not a hostname, address or subnet "
                               f"(it can't have a port or http://), ignored.")

    def _add(self, entry):
        network = entry.strip('[]')
        # 192.168.1.* is a subnet. As a hostname pattern it would also be "192.168.1.example.com"
        octets = network.split('.')
        fixed = [o for o in octets if o != '*']
        if fixed and len(fixed) < len(octets) <= 4 and fixed == octets[:len(fixed)] and all(o.isdecimal() for o in fixed):
            network = '.'.join(fixed + ['0'] * (4 - len(fixed))) + f'/{8 * len(fixed)}'
        try:
            self._networks.append(ipaddress.ip_network(network, strict=False))
            return True
        except ValueError:
            pass
        # A * on its own would be every container name and nothing else, whoever writes that wants
        # ALLOW_IANA_RESTRICTED_ADDRESSES=true
        if not re.fullmatch(r'[\w.*-]+', entry) or re.fullmatch(r'[\d.*]+', entry):
            return False
        under, name = (r'.+\.', entry[2:]) if entry.startswith('*.') else ('', entry)
        self._hostnames.append(re.compile(under + r'[^.]*'.join(re.escape(part) for part in name.rstrip('.').split('*'))))
        return True

    def allows(self, hostname, ip):
        # ::ffff:192.168.1.5 connects to 192.168.1.5
        ip = getattr(ip, 'ipv4_mapped', None) or ip
        if any(ip.version == network.version and ip in network for network in self._networks):
            return True
        # Whoever controls the DNS of a listed hostname chooses where it goes. Never to link-local, the cloud
        # metadata service (169.254.169.254) is there: that takes an entry with the address
        if ip.is_link_local:
            return False
        hostname = hostname.lower().rstrip('.')
        return any(pattern.fullmatch(hostname) for pattern in self._hostnames)


_parse_private_hosts = functools.lru_cache(maxsize=8)(_PrivateHosts)


def is_private_host_allowed(hostname, ip):
    """Is this private/reserved address, that hostname resolved to, one that ALLOW_IANA_PRIVATE_HOSTS allows?
    For everything that connects somewhere: watches, notifications, proxies, browsers, the AI endpoint."""
    return _parse_private_hosts(os.getenv('ALLOW_IANA_PRIVATE_HOSTS', '')).allows(hostname, ip)


# fe80::/10 itself. Not ip.is_link_local: from Python 3.13 that is also True for an IPv4-mapped
# address such as ::ffff:169.254.169.254, which is not link-local IPv6 at all - it is IPv4 cloud
# metadata, and connecting to it works.
_IPV6_LINK_LOCAL_NETWORK = ipaddress.ip_network('fe80::/10')


def _is_unreachable_link_local(family, ip, sockaddr):
    """True for an IPv6 link-local address that arrived with no zone id, i.e. one nothing can
    connect to.

    fe80::/10 is only routable together with an interface scope ('fe80::1%eth0'). DNS AAAA
    records cannot carry a zone id, so a link-local answer from getaddrinfo() comes back with
    sin6_scope_id == 0 and connect() rejects it outright (EINVAL on Linux) - it is a dead
    record, not a route into the fetcher's link segment.

    Deliberately narrow:
      * Only a real fe80::/10 address. IPv4 link-local (169.254.0.0/16, and with it
        169.254.169.254 cloud metadata) is NOT covered, however it is written: as an A record
        or wrapped in IPv6 (::ffff:169.254.169.254). That one IS reachable and must stay blocked.
      * A scoped literal such as http://[fe80::1%25eth0]/ resolves with scope_id != 0 and so
        is not covered either.
      * Only on Linux, where the refusal by connect() is known. Other systems can pick a default
        interface for an address without a zone id, so there the record still blocks the hostname.
    """
    return (
        sys.platform.startswith('linux')
        and family == socket.AF_INET6
        and isinstance(ip, ipaddress.IPv6Address)
        and ip.ipv4_mapped is None
        and ip in _IPV6_LINK_LOCAL_NETWORK
        and len(sockaddr) > 3
        and sockaddr[3] == 0
    )


def is_private_hostname(hostname, classify_only=False):
    """Return True if hostname resolves to an IANA-restricted (private/reserved/non-global) IP address.

    classify_only=True is for callers that only want to know whether a host is local
    (e.g. picking a longer LLM timeout) and are not refusing anything - logs at debug
    instead of a misleading "refused" warning (issue #4700). ALLOW_IANA_PRIVATE_HOSTS makes no difference for
    these, a local host is local whether it is allowed or not.

    Unresolvable hostnames return False (allow them) — DNS may be temporarily unavailable
    or the domain not yet live. The actual DNS rebinding attack is mitigated by fetch-time
    re-validation in requests.py, not by blocking unresolvable domains at add-time.
    Never cached — callers that need fresh DNS resolution (e.g. at fetch time) can call
    this directly without going through the lru_cached is_safe_valid_url().

    A hostname is refused if ANY of its A/AAAA records is off-limits: a name that answers
    with one public and one CGNAT address is still a route to the CGNAT address.

    ONE exception, and it is narrow (see _is_unreachable_link_local): a bare IPv6 link-local
    AAAA record alongside at least one address we would allow. Plenty of real sites publish a
    junk 'fe80::...' AAAA - it is the server's own NIC autoconf address leaked into DNS by a
    misconfigured control panel - and refusing the whole hostname over a record nothing can
    connect to blocks legitimate sites for no security gain.
    """
    allowed_addresses = 0
    deferred = []  # unreachable link-local records - only fatal if nothing else resolves

    try:
        for info in socket.getaddrinfo(hostname, None):
            family, sockaddr = info[0], info[4]
            ip = ipaddress.ip_address(sockaddr[0])
            blocked, why = is_special_purpose_ip(ip)
            if not blocked or (not classify_only and is_private_host_allowed(hostname, ip)):
                allowed_addresses += 1
                continue
            if _is_unreachable_link_local(family, ip, sockaddr):
                deferred.append(ip)
                continue
            if classify_only:
                logger.debug(f"Hostname '{hostname}' resolves to {ip} which is {why}.")
            else:
                logger.warning(f"Hostname '{hostname}' resolves to {ip} which is {why} — refused.")
            return True
    except socket.gaierror as e:
        # Asked from inside refuse_restricted_addresses() (a redirect hop), the resolver itself already refused it.
        # Imported here, that module imports this one.
        from changedetectionio.restricted_address_guard import RestrictedAddressRefused
        if isinstance(e, RestrictedAddressRefused):
            return True
        (logger.debug if classify_only else logger.warning)(f"{hostname} error checking {str(e)}")
        return False
    except ValueError as e:
        # getaddrinfo handed back something ip_address() won't parse - fail closed.
        logger.warning(f"Hostname '{hostname}' produced an unparseable address ({e}) — refused.")
        return True

    if deferred and not allowed_addresses:
        # Every answer was link-local. Nothing legitimate looks like this, and it is what
        # deliberately pointing a public name at the fetcher's own link segment would look
        # like, so keep refusing it.
        link_local_addresses = ', '.join(str(i) for i in deferred)
        if classify_only:
            logger.debug(f"Hostname '{hostname}' resolves only to link-local addresses ({link_local_addresses}).")
        else:
            logger.warning(f"Hostname '{hostname}' resolves only to link-local addresses ({link_local_addresses}) — refused.")
        return True
    if deferred:
        logger.debug(f"Hostname '{hostname}' has unroutable link-local AAAA record(s) "
                     f"({', '.join(str(i) for i in deferred)}) - ignored, it also resolves to "
                     f"{allowed_addresses} usable address(es).")

    (logger.debug if classify_only else logger.info)(f"Hostname '{hostname}' is NOT private/IANA restricted.")
    return False


def extract_url_hostnames(url):
    """Return every hostname this URL could resolve to under different URL parsers.

    Why: urllib's urlparse() and urllib3's parse_url() disagree on URLs containing
    a backslash (e.g. http://INTERNAL:8888\\@PUBLIC/ — urlparse extracts PUBLIC, but
    urllib3/requests will actually connect to INTERNAL). Any SSRF check that trusts
    only one parser can be bypassed by the other. Callers should reject the fetch
    if ANY hostname returned here is private/reserved.

    See GHSA-rph4-96w6-q594.
    """
    hostnames = set()
    try:
        h = urlparse(url).hostname
        if h:
            hostnames.add(h)
    except Exception:
        pass
    try:
        from urllib3.util.url import parse_url as _u3_parse_url
        u3 = _u3_parse_url(url)
        if u3.host:
            # urllib3 keeps IPv6 brackets in `.host`; strip them so socket.getaddrinfo() accepts the literal.
            hostnames.add(u3.host.strip('[]'))
    except Exception:
        pass
    return hostnames


def is_url_private_or_parser_confused(url):
    """SSRF gate that defends against urlparse/urllib3 parser-differential attacks.

    Returns True (block the fetch) when:
      * the URL contains a backslash — no legitimate URL needs one, and it is the
        established vector for the parser-differential bypass (GHSA-rph4-96w6-q594), OR
      * any hostname produced by urlparse OR urllib3 resolves to an address that
        is_special_purpose_ip() refuses (private, loopback, link-local, reserved,
        multicast, CGNAT/RFC 6598 or otherwise not globally reachable).
    """
    if '\\' in url:
        logger.warning(f"URL '{url}' contains a backslash — rejected to prevent urlparse/urllib3 parser-differential SSRF.")
        return True
    for hostname in extract_url_hostnames(url):
        if is_private_hostname(hostname):
            return True
    return False


def notification_private_destinations_allowed():
    """May a notification go to a private/reserved address? ALLOW_IANA_RESTRICTED_ADDRESSES=true allows them
    for everything, ALLOW_NOTIFICATION_DESTINATION_IANA_PRIVATE=true for notifications only (a ntfy, Gotify or
    mail server on the local network, while watches still may not fetch from it)."""
    import os
    from changedetectionio.strtobool import strtobool
    return bool(strtobool(os.getenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false'))
                or strtobool(os.getenv('ALLOW_NOTIFICATION_DESTINATION_IANA_PRIVATE', 'false')))


def _private_addresses_allowed_by(override_env):
    import os
    from changedetectionio.strtobool import strtobool
    return bool(strtobool(os.getenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false'))
                or strtobool(os.getenv(override_env, 'false')))


def _settings_endpoint_allowed(url, override_env, what):
    """(ok, reason) for an address that was typed into the settings page and that the server (or its browser)
    then connects to. Never with the URL in the reason, a proxy URL has its password in it."""
    if _private_addresses_allowed_by(override_env) or not url or not url.strip():
        return True, ''
    if is_url_private_or_parser_confused(url.strip()):
        return False, _settings_endpoint_refusal_message(override_env, what)
    return True, ''


def _settings_endpoint_refusal_message(override_env, what, name=None):
    """name: what it is called in Settings, so the message says which one. Never its URL."""
    which = f'The {what} "{name}" (added in Settings)' if name else f"This {what}"
    return (f"{which} is at a private or reserved address, which is not allowed. "
            f"Set {override_env}=true to allow it (or ALLOW_IANA_RESTRICTED_ADDRESSES=true, which allows "
            f"it for everything), or add its hostname or address to ALLOW_IANA_PRIVATE_HOSTS, and restart.")


def settings_proxy_refusal_message(name=None):
    """What a watch says (last_error) when its proxy from Settings turned out to be at a private address."""
    return _settings_endpoint_refusal_message('ALLOW_PROXIES_IANA_PRIVATE', 'proxy', name)


def settings_browser_refusal_message(name=None):
    return _settings_endpoint_refusal_message('ALLOW_BROWSERS_IANA_PRIVATE', 'browser', name)


def settings_proxies_refused(requests_settings):
    """The refusal message for every proxy saved in Settings that a check may not use, by its name.
    These were saved before the private address limit (or before the address became a private one), a check
    that uses one is refused. Looks hostnames up, so for the settings page only, never per watch."""
    refused = []
    for entry in requests_settings.get('extra_proxies') or []:
        name, url = (entry.get('proxy_name') or '').strip(), (entry.get('proxy_url') or '').strip()
        if name and url and not is_settings_proxy_url_allowed(url)[0]:
            refused.append(settings_proxy_refusal_message(name))
    return refused


def settings_browsers_refused(browser_config_store):
    """Same as settings_proxies_refused(), for the saved browsers that connect to an address of their own."""
    refused = []
    for browser in browser_config_store.all().values():
        url = browser['browser_config'].get('connection_url')
        if url and not is_settings_browser_url_allowed(url)[0]:
            refused.append(settings_browser_refusal_message(browser.get('label')))
    return refused


def settings_proxies_may_be_private():
    """ALLOW_PROXIES_IANA_PRIVATE=true: a proxy added in Settings may be at a private address
    (ALLOW_IANA_RESTRICTED_ADDRESSES=true allows it for everything)."""
    return _private_addresses_allowed_by('ALLOW_PROXIES_IANA_PRIVATE')


def is_settings_proxy_url_allowed(url):
    """A proxy added in Settings (the Proxies page). The ones in proxies.json are the operator's own and are not
    asked about here."""
    return _settings_endpoint_allowed(url, 'ALLOW_PROXIES_IANA_PRIVATE', 'proxy')


def is_settings_browser_url_allowed(url):
    """A browser added in Settings (the Browsers page). ALLOW_BROWSERS_IANA_PRIVATE=true allows private
    addresses for these only."""
    return _settings_endpoint_allowed(url, 'ALLOW_BROWSERS_IANA_PRIVATE', 'browser')


def is_fetch_url_allowed(url):
    """THE single gate for "is the server allowed to fetch this URL?".

    Returns (ok: bool, reason: str) — `reason` is safe to show the user.

    Call this from EVERY entry point that causes a server-side fetch. The checks used to live
    inline in difference_detection_processor.call_browser(), on the documented assumption that
    "every fetch goes through call_browser()". That stopped being true once the live Browser
    Steps UI and the Add Watch snapshot preview grew their own fetch paths — each silently
    skipped both the file:// and the private-IP gate (GHSA-hm22-wg2m-35v4, GHSA-56fq-63vj-9992).
    Rather than re-assert that invariant, every fetch path now calls this function.

    Layers, in order:
      1. Render Jinja2 and strip the 'source:' meta prefix, so what gets checked is what the
         browser/requests library will actually be handed. Stripping is load-bearing, not
         cosmetic: urlparse('source:http://127.0.0.1/') reports NO hostname at all, so an
         unstripped value sails straight past the private-IP check in step 5.
      2. file:// refused unless ALLOW_FILE_URI=true. Checked explicitly rather than leaning on
         is_safe_valid_url()'s scheme allowlist, because an operator who loosened
         SAFE_PROTOCOL_REGEX for some other scheme should not silently get local file reads too.
      3. Backslash rejection (GHSA-rph4-96w6-q594) — unconditional, including when the operator
         has opted into private addresses.
      4. is_safe_valid_url() — scheme allowlist, '<>' rejection, validators.url().
      5. Non-globally-reachable address rejection, unless ALLOW_IANA_RESTRICTED_ADDRESSES=true.
         This step owns no logic of its own: it delegates to is_private_hostname() ->
         is_special_purpose_ip(), which is the single list of refused address classes
         (private, loopback, link-local, reserved, multicast, RFC 6598 CGNAT, ...). Add new
         ranges there and every fetch path, the notification handlers and the LLM api_base
         check pick them up together — see GHSA-gwph-fp79-379w, where CGNAT space was missing
         from that predicate and so this gate let 100.64.0.0/10 through.

    Step 5 performs DNS resolution and therefore blocks. From async code call
    validate_fetch_url_async() instead so the event loop keeps turning.

    Note this validates one URL, not a redirect chain. content_fetchers/requests.py follows
    redirects manually and re-checks each hop; the Chromium-based fetchers cannot do that yet,
    so an open redirect on a public host remains a known gap for those backends.
    """
    import os
    import re
    from changedetectionio.strtobool import strtobool
    from changedetectionio.jinja2_custom import JINJA2_MARKER_PATTERN, render as jinja_render

    if not url or not isinstance(url, str) or not url.strip():
        return False, "No URL specified."

    url = url.strip()

    # Jinja2 first — the fetch uses the rendered value, so the rendered value is what must pass.
    if JINJA2_MARKER_PATTERN.search(url):
        try:
            url = jinja_render(template_str=url).strip()
        except Exception as e:
            logger.error(f"URL '{url}' is not valid Jinja2? {str(e)}")
            return False, "The URL contains invalid Jinja2 template syntax."

    # 'source:' is our own meta prefix meaning "return the raw source"; it is not part of the
    # URL that gets fetched. Must be removed before any hostname parsing happens - see step 1 above.
    url = re.sub(r'^source:', '', url, flags=re.IGNORECASE).strip()

    if re.match(r'^file:', url, re.IGNORECASE) and not strtobool(os.getenv('ALLOW_FILE_URI', 'false')):
        logger.warning(f"Fetch blocked: file:// access is disabled (ALLOW_FILE_URI) - '{url}'")
        return False, "file:// type access is denied for security reasons."

    # Checked here in its own right, not left to is_safe_valid_url()/is_url_private_or_parser_confused():
    # a backslash is never legitimate in a URL, so it must be refused even when the operator has
    # opted into private addresses with ALLOW_IANA_RESTRICTED_ADDRESSES (GHSA-rph4-96w6-q594).
    if '\\' in url:
        logger.warning(f"Fetch blocked: '{url}' contains a backslash (parser-differential SSRF vector).")
        return False, f"Fetch blocked: '{url}' contains a parser-differential payload (backslash)."

    if not is_safe_valid_url(url):
        return False, "The URL is invalid or uses an unsupported protocol."

    if not strtobool(os.getenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')):
        if is_url_private_or_parser_confused(url):
            return False, (
                f"Fetch blocked: '{url}' resolves to a private/reserved IP address "
                f"or contains a parser-differential payload. "
                f"Set ALLOW_IANA_RESTRICTED_ADDRESSES=true to allow, or add only its hostname or address to "
                f"ALLOW_IANA_PRIVATE_HOSTS."
            )

    return True, ''


def validate_fetch_url(url):
    """is_fetch_url_allowed() as an assertion - raises ValueError with the reason.

    Use at fetch entry points that should abort loudly (the message surfaces to the user as a
    watch error or an HTTP 400). Blocks on DNS; from async code use validate_fetch_url_async().
    """
    ok, reason = is_fetch_url_allowed(url)
    if not ok:
        raise ValueError(reason)


async def validate_fetch_url_async(url):
    """validate_fetch_url() with the DNS lookup pushed to a thread so the event loop isn't blocked."""
    import asyncio
    loop = asyncio.get_running_loop()
    ok, reason = await loop.run_in_executor(None, is_fetch_url_allowed, url)
    if not ok:
        raise ValueError(reason)


def is_llm_api_base_safe(api_base):
    """SSRF guard for the LLM `api_base` setting (GHSA-jrxm-qjfh-g54f).

    Returns (ok: bool, reason: str). Empty/None api_base is allowed (cloud providers
    don't need it). When ALLOW_IANA_RESTRICTED_ADDRESSES=true the check is bypassed
    so operators can intentionally point at local Ollama / vLLM / LM Studio.

    Call this from EVERY write path that accepts `llm.api_base` from the user —
    form validation, AJAX endpoints, and any future REST/import endpoint. The
    existing call sites are forms.py (validateLLMApiBaseSafe) and
    blueprint/settings/llm/__init__.py (both /models and /test).
    """
    import os
    from changedetectionio.strtobool import strtobool
    from flask_babel import gettext

    if not api_base or not api_base.strip():
        return True, ''

    if strtobool(os.getenv('ALLOW_IANA_RESTRICTED_ADDRESSES', 'false')):
        return True, ''

    api_base = api_base.strip()

    if not is_safe_valid_url(api_base):
        return False, gettext("API Base URL is not a valid http(s) URL.")

    hostname = urlparse(api_base).hostname
    if hostname and is_private_hostname(hostname):
        return False, gettext(
            "API Base URL resolves to a private, loopback, link-local or reserved "
            "IP address and was blocked to prevent SSRF. To allow LLM endpoints on private networks "
            "(e.g. a local Ollama server) set the environment variable "
            "ALLOW_IANA_RESTRICTED_ADDRESSES=true and restart."
        )

    return True, ''


def is_safe_valid_url(test_url):
    from changedetectionio import strtobool
    from changedetectionio.jinja2_custom import JINJA2_MARKER_PATTERN, render as jinja_render
    import os
    import validators

    # Validate input type first - must be a non-empty string
    if test_url is None:
        logger.warning('URL validation failed: URL is None')
        return False

    if not isinstance(test_url, str):
        logger.warning(f'URL validation failed: URL must be a string, got {type(test_url).__name__}')
        return False

    if not test_url.strip():
        logger.warning('URL validation failed: URL is empty or whitespace only')
        return False

    # Per-request cache: same URL is often validated 2-3x per watchlist render (sort + display).
    # Flask's g is scoped to one request and auto-cleared on teardown, so dynamic Jinja2 URLs
    # like {{microtime()}} are always re-evaluated on the next request.
    # Falls back gracefully when called outside a request context (e.g. background workers).
    _cache_key = test_url
    try:
        from flask import g
        _cache = g.setdefault('_url_validation_cache', {})
        if _cache_key in _cache:
            return _cache[_cache_key]
    except RuntimeError:
        _cache = None  # No app context

    allow_file_access = strtobool(os.getenv('ALLOW_FILE_URI', 'false'))
    # Only what a fetcher can load. Another scheme (ftp:// with a fetcher that takes it, say) is the operator's
    # to allow, with SAFE_PROTOCOL_REGEX
    # `requests` itself (plain fetcher) doesnt support ftp:// anyway
    safe_protocol_regex = '^(http|https|file):' if allow_file_access else '^(http|https):'

    # See https://github.com/dgtlmoon/changedetection.io/issues/1358

    # Remove 'source:' prefix so we dont get 'source:javascript:' etc
    # 'source:' is a valid way to tell us to return the source

    r = re.compile('^source:', re.IGNORECASE)
    test_url = r.sub('', test_url)

    # Check the actual rendered URL in case of any Jinja markup
    # Only run jinja_render when the URL actually contains Jinja2 syntax - creating a new
    # ImmutableSandboxedEnvironment is expensive and is called once per watch per page load
    if JINJA2_MARKER_PATTERN.search(test_url):
        try:
            test_url = jinja_render(test_url)
        except Exception as e:
            logger.error(f'URL "{test_url}" is not correct Jinja2? {str(e)}')
            return False

    # Check query parameters and fragment
    if re.search(r'[<>]', test_url):
        logger.warning(f'URL "{test_url}" contains suspicious characters')
        return False

    # Reject backslashes — urllib's urlparse and urllib3's parse_url disagree on URLs containing
    # a backslash (e.g. http://INTERNAL:8888\@PUBLIC/), which is the documented SSRF bypass in
    # GHSA-rph4-96w6-q594. A backslash has no legitimate use in an HTTP URL, so block at add-time.
    if '\\' in test_url:
        logger.warning(f'URL "{test_url}" contains a backslash — rejected (parser-differential SSRF vector).')
        return False

    # Normalize URL encoding - handle both encoded and unencoded query parameters
    test_url = normalize_url_encoding(test_url)

    # Be sure the protocol is safe (no file, etcetc)
    pattern = re.compile(os.getenv('SAFE_PROTOCOL_REGEX', safe_protocol_regex), re.IGNORECASE)
    if not pattern.match(test_url.strip()):
        logger.warning(f'URL "{test_url}" is not safe, aborting. (The schemes that are allowed can be set with SAFE_PROTOCOL_REGEX)')
        return False

    # If hosts that only contain alphanumerics are allowed ("localhost" for example)
    allow_simplehost = not strtobool(os.getenv('BLOCK_SIMPLEHOSTS', 'False'))
    try:
        if not test_url.strip().lower().startswith('file:') and not validators.url(test_url, simple_host=allow_simplehost):
            logger.warning(f'URL "{test_url}" failed validation, aborting.')
            return False
    except validators.ValidationError:
        logger.warning(f'URL f"{test_url}" failed validation, aborting.')
        return False

    if _cache is not None:
        _cache[_cache_key] = True
    return True

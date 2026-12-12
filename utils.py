import ipaddress
import socket
from urllib.parse import urlparse, urljoin

import requests


def _blocked_ip(addr) -> bool:
    return (addr.is_loopback or addr.is_private or addr.is_link_local
            or addr.is_reserved or addr.is_multicast or addr.is_unspecified)


def is_safe_url(url: str) -> bool:
    """SSRF guard: reject URLs whose host is, or resolves to, a non-public address."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https'):
            return False
        host = parsed.hostname or ''
        if not host or host.lower() in ('localhost', '0.0.0.0'):
            return False
        # Resolve now, so a public-looking hostname pointing at an internal IP is caught.
        for info in socket.getaddrinfo(host, parsed.port or None, proto=socket.IPPROTO_TCP):
            ip = info[4][0].split('%', 1)[0]
            if _blocked_ip(ipaddress.ip_address(ip)):
                return False
        return True
    except (socket.gaierror, UnicodeError, ValueError, OSError):
        return False


def safe_get(url, timeout, session=None, max_hops=5, **kwargs):
    """GET a user-supplied URL, re-checking is_safe_url on every redirect hop.

    One session for all hops, so cookies set before a redirect are kept.
    Returns the final response, or None if any hop is blocked or there are too many.
    """
    sess = session or requests.Session()
    try:
        for _ in range(max_hops + 1):
            if not is_safe_url(url):
                return None
            resp = sess.get(url, timeout=timeout, allow_redirects=False, **kwargs)
            if resp.is_redirect and resp.headers.get('Location'):
                url = urljoin(url, resp.headers['Location'])
                resp.close()
                continue
            return resp
        return None
    finally:
        if session is None:
            sess.close()

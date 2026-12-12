import ipaddress
import socket
from urllib.parse import urlparse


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

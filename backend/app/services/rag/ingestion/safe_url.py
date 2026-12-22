"""
SSRF guard for URLs that staff ask the server to fetch or clone
(docs/design-rag.md section 8.1).

Rules:
- Only http/https, a host, and no credentials embedded in the URL.
- The host is resolved once and every resolved address must be public. The
  caller then connects to that checked address (pinned), so a DNS answer cannot
  change between the check and the connection (DNS rebinding).
- Hosts on the repository allow-list are trusted by name and may resolve to a
  private address (a campus GitLab can), but never to loopback, link-local
  (which includes the cloud metadata address 169.254.169.254) or unspecified
  addresses.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import SplitResult, urlsplit

from .errors import UnsafeURLError

GetAddrInfo = Callable[..., Awaitable[list[tuple]]]


def is_blocked_address(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_private: bool = False
) -> bool:
    """True if connecting to `ip` must be refused."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (
        ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_multicast
        or ip.is_reserved
    ):
        return True
    if allow_private:
        return False
    return not ip.is_global


def parse_http_url(url: str) -> SplitResult:
    """Parse and validate the shape of an http(s) URL (no network access)."""
    try:
        parts = urlsplit(url.strip())
        _ = parts.port  # raises ValueError on a malformed port
    except ValueError as exc:
        raise UnsafeURLError("Not a valid URL") from exc
    if parts.scheme not in ("http", "https"):
        raise UnsafeURLError("Only http and https URLs are allowed")
    if not parts.hostname:
        raise UnsafeURLError("The URL has no host")
    if parts.username is not None or parts.password is not None:
        raise UnsafeURLError("URLs must not contain credentials")
    return parts


def validate_repo_url(
    url: str, allowed_hosts: list[str] | tuple[str, ...]
) -> SplitResult:
    """A repository URL must be https on one of the allow-listed hosts."""
    parts = parse_http_url(url)
    if parts.scheme != "https":
        raise UnsafeURLError("Repository URLs must use https")
    allowed = {h.lower() for h in allowed_hosts}
    if (parts.hostname or "").lower() not in allowed:
        raise UnsafeURLError(
            "Repositories can only be cloned from: " + ", ".join(sorted(allowed))
        )
    return parts


async def resolve_host(
    host: str,
    port: int,
    *,
    allow_private: bool = False,
    getaddrinfo: GetAddrInfo | None = None,
) -> list[str]:
    """
    Resolve `host` and return its addresses, raising `UnsafeURLError` if any of
    them is not allowed. Every address is checked, not just the first.
    """
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None

    if literal is not None:
        addresses = [str(literal)]
    else:
        lookup = getaddrinfo or asyncio.get_running_loop().getaddrinfo
        try:
            infos = await lookup(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise UnsafeURLError(f"Could not resolve host {host!r}") from exc
        addresses = list(dict.fromkeys(info[4][0] for info in infos))

    if not addresses:
        raise UnsafeURLError(f"Could not resolve host {host!r}")
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        if is_blocked_address(ip, allow_private=allow_private):
            raise UnsafeURLError(f"{host!r} resolves to a blocked address ({address})")
    return addresses

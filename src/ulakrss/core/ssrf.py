"""SSRF-safe URL validation and outbound HTTP fetching for feeds and articles."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urljoin, urlsplit

import httpx

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

ALLOWED_SCHEMES = frozenset({"http", "https"})

# Explicit defense-in-depth CIDR blocks covering loopback, RFC1918, CGNAT,
# link-local / cloud metadata (169.254.169.254), multicast, and reserved ranges.
BLOCKED_IPV4_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
)

BLOCKED_IPV6_NETWORKS = (
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("100::/64"),
    ipaddress.ip_network("2001:db8::/32"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
)

REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})


class SSRFBlockedError(ValueError):
    """Raised when an outbound URL resolves to a disallowed scheme, host, or IP."""


class ResponseTooLargeError(ValueError):
    """Raised when a remote HTTP response exceeds the configured byte limit."""


def is_ip_blocked(ip: IPAddress) -> bool:
    """Return True if the given IP address is private, loopback, metadata, or non-global."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return is_ip_blocked(ip.ipv4_mapped)

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        return True

    networks = (
        BLOCKED_IPV4_NETWORKS
        if isinstance(ip, ipaddress.IPv4Address)
        else BLOCKED_IPV6_NETWORKS
    )
    return any(ip in net for net in networks)


def _parse_and_check_url_syntax(url: str) -> tuple[str, int]:
    """Validate URL scheme and host syntax and return (hostname, port)."""
    if not url or any(ch.isspace() for ch in url.strip()):
        raise SSRFBlockedError("URL must be non-empty and free of embedded whitespace.")

    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise SSRFBlockedError(f"Disallowed URL scheme: {scheme!r}")

    if parsed.username is not None or parsed.password is not None:
        raise SSRFBlockedError("Credentials embedded in URLs are not allowed.")

    hostname = parsed.hostname
    if not hostname:
        raise SSRFBlockedError("URL must include a valid hostname.")

    lowered = hostname.lower().rstrip(".")
    if lowered == "localhost" or lowered.endswith(".localhost") or lowered.endswith(".local"):
        raise SSRFBlockedError(f"Disallowed local hostname: {hostname!r}")

    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise SSRFBlockedError("Invalid port in URL.") from exc

    return hostname, port


ResolverFn = Callable[[str, int], Awaitable[list[str]]]


async def default_dns_resolver(hostname: str, port: int) -> list[str]:
    """Resolve a hostname asynchronously using the system resolver."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"DNS resolution failed for host {hostname!r}.") from exc

    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr:
            ip_str = str(sockaddr[0])
            if ip_str not in ips:
                ips.append(ip_str)
    return ips


async def validate_url(
    url: str,
    *,
    resolver: ResolverFn | None = None,
) -> list[str]:
    """Validate URL syntax, resolve DNS, and ensure every resolved IP is globally routable."""
    hostname, port = _parse_and_check_url_syntax(url)

    # Check if hostname is already an IP literal
    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if is_ip_blocked(ip_literal):
            raise SSRFBlockedError(f"Blocked IP address: {ip_literal}")
        return [str(ip_literal)]

    resolve = resolver or default_dns_resolver
    resolved_ips = await resolve(hostname, port)
    if not resolved_ips:
        raise SSRFBlockedError(f"Hostname {hostname!r} did not resolve to any IP addresses.")

    for ip_str in resolved_ips:
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError as exc:
            raise SSRFBlockedError(f"Invalid resolved IP address: {ip_str!r}") from exc
        if is_ip_blocked(ip_obj):
            raise SSRFBlockedError(
                f"Hostname {hostname!r} resolved to blocked IP address {ip_obj}."
            )

    return resolved_ips


def validate_url_sync(url: str) -> list[str]:
    """Synchronous URL validator (suitable for sync hooks such as WeasyPrint url_fetcher)."""
    hostname, port = _parse_and_check_url_syntax(url)
    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if is_ip_blocked(ip_literal):
            raise SSRFBlockedError(f"Blocked IP address: {ip_literal}")
        return [str(ip_literal)]

    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"DNS resolution failed for host {hostname!r}.") from exc

    ips: list[str] = []
    for info in infos:
        ip_str = str(info[4][0])
        ip_obj = ipaddress.ip_address(ip_str)
        if is_ip_blocked(ip_obj):
            raise SSRFBlockedError(
                f"Hostname {hostname!r} resolved to blocked IP address {ip_obj}."
            )
        if ip_str not in ips:
            ips.append(ip_str)

    if not ips:
        raise SSRFBlockedError(f"Hostname {hostname!r} did not resolve to any IP addresses.")
    return ips


async def safe_fetch(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout_seconds: float = 15.0,
    max_redirects: int = 5,
    max_bytes: int = 10 * 1024 * 1024,
    client: httpx.AsyncClient | None = None,
    resolver: ResolverFn | None = None,
) -> httpx.Response:
    """Fetch a URL via HTTP GET while enforcing SSRF checks on every redirect hop."""
    current_url = url.strip()
    owns_client = client is None
    http_client = client or httpx.AsyncClient(
        timeout=httpx.Timeout(timeout_seconds),
        follow_redirects=False,
    )

    try:
        for _hop in range(max_redirects + 1):
            await validate_url(current_url, resolver=resolver)
            async with http_client.stream(
                "GET",
                current_url,
                headers=headers,
                follow_redirects=False,
            ) as response:
                if response.status_code in REDIRECT_STATUS_CODES:
                    location = response.headers.get("location")
                    if not location:
                        return response
                    current_url = urljoin(current_url, location)
                    continue

                chunks: list[bytes] = []
                total_bytes = 0
                async for chunk in response.aiter_bytes():
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        raise ResponseTooLargeError(
                            f"Response from {current_url!r} exceeded {max_bytes} bytes."
                        )
                    chunks.append(chunk)

                content = b"".join(chunks)
                # response.aiter_bytes() already decompressed the body; strip
                # Content-Encoding so constructing a new httpx.Response does not
                # attempt to decode gzip/deflate/br a second time.
                cleaned_headers = httpx.Headers(
                    (k, v)
                    for k, v in response.headers.multi_items()
                    if k.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
                )
                return httpx.Response(
                    status_code=response.status_code,
                    headers=cleaned_headers,
                    content=content,
                    request=response.request,
                )

        raise SSRFBlockedError(f"Too many redirects (>{max_redirects}) fetching {url!r}.")
    finally:
        if owns_client:
            await http_client.aclose()

"""SSRF-safe URL validation, IP-pinned outbound transport, and HTTP fetching."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpcore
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

_LINK_LOCAL_V4 = ipaddress.ip_network("169.254.0.0/16")
_LINK_LOCAL_V6 = ipaddress.ip_network("fe80::/10")

REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})

ResolverFn = Callable[[str, int], Awaitable[list[str]]]
SyncResolverFn = Callable[[str, int], list[str]]

# Stores per-request validated IP literals keyed by (normalized_hostname, port)
# so httpcore's TCP dialer connects strictly to the validated IP rather than re-resolving DNS.
_PINNED_IPS_VAR: ContextVar[dict[tuple[str, int], list[str]] | None] = ContextVar(
    "ulakrss_ssrf_pinned_ips",
    default=None,
)
_ACTIVE_ALLOWED_ENDPOINTS_VAR: ContextVar[tuple[str, ...] | None] = ContextVar(
    "ulakrss_ssrf_allowed_private_endpoints",
    default=None,
)
_ACTIVE_RESOLVER_VAR: ContextVar[ResolverFn | None] = ContextVar(
    "ulakrss_ssrf_active_resolver",
    default=None,
)


class SSRFBlockedError(ValueError):
    """Raised when an outbound URL resolves to a disallowed scheme, host, or IP."""


class ResponseTooLargeError(ValueError):
    """Raised when a remote HTTP response exceeds the configured byte limit."""


@dataclass(frozen=True, slots=True)
class OutboundPolicy:
    """Explicit outbound network policy configuration."""

    allowed_private_endpoints: tuple[str, ...] = ()
    allow_private_by_policy: bool = False


def get_active_allowed_private_endpoints() -> tuple[str, ...]:
    """Return active ContextVar-scoped private endpoint allowlist entries, if any."""
    return _ACTIVE_ALLOWED_ENDPOINTS_VAR.get() or ()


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


def _normalize_host(hostname: str) -> str:
    return hostname.strip().lower().rstrip(".")


def _parse_allowlist_entry(
    raw_entry: str,
) -> tuple[str, tuple[Any, ...]] | None:
    """Parse an operator allowlist entry into a typed matcher tuple."""
    entry = raw_entry.strip()
    if not entry:
        return None

    # 1. CIDR or bare IP literal
    try:
        net = ipaddress.ip_network(entry, strict=False)
        return ("network", (net,))
    except ValueError:
        pass

    # 2. Full URL origin (e.g. http://ollama:11434 or https://vllm.internal:8443/v1)
    if "://" in entry:
        parsed = urlsplit(entry)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        if not host or scheme not in ALLOWED_SCHEMES:
            return None
        try:
            port = parsed.port or (443 if scheme == "https" else 80)
        except ValueError:
            return None
        return ("origin", (scheme, _normalize_host(host), port))

    # 3. host:port (including [::1]:11434)
    if entry.startswith("[") and "]:" in entry:
        host_part, _, port_str = entry[1:].partition("]:")
        if host_part and port_str.isdigit():
            return ("host_port", (_normalize_host(host_part), int(port_str)))
    elif entry.count(":") == 1:
        host_part, _, port_str = entry.partition(":")
        if host_part and port_str.isdigit():
            return ("host_port", (_normalize_host(host_part), int(port_str)))

    # 4. Bare hostname
    return ("host", (_normalize_host(entry),))


def _host_matches_allowlist(
    *,
    scheme: str | None,
    hostname: str,
    port: int,
    allowed_entries: Sequence[str],
) -> bool:
    norm_host = _normalize_host(hostname)
    for raw in allowed_entries:
        parsed = _parse_allowlist_entry(raw)
        if parsed is None:
            continue
        kind, value = parsed
        if kind == "origin" and scheme is not None and value == (scheme.lower(), norm_host, port):
            return True
        if kind == "host_port" and value == (norm_host, port):
            return True
        if kind == "host" and value == (norm_host,):
            return True
    return False


def is_private_endpoint_allowed(
    *,
    scheme: str | None,
    hostname: str,
    port: int,
    ip_obj: IPAddress,
    allowed_entries: Sequence[str],
) -> bool:
    """Check whether an operator explicitly approved this private/local endpoint."""
    if not allowed_entries:
        return False

    target_ip = (
        ip_obj.ipv4_mapped
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None
        else ip_obj
    )
    is_link_local = (
        target_ip in _LINK_LOCAL_V4
        if isinstance(target_ip, ipaddress.IPv4Address)
        else target_ip in _LINK_LOCAL_V6
    )

    # Approve private/loopback host/origin unless resolved IP is link-local/metadata.
    if not is_link_local and _host_matches_allowlist(
        scheme=scheme,
        hostname=hostname,
        port=port,
        allowed_entries=allowed_entries,
    ):
        return True

    for raw in allowed_entries:
        parsed = _parse_allowlist_entry(raw)
        if parsed is None or parsed[0] != "network":
            continue
        (net,) = parsed[1]
        if target_ip in net:
            # Never permit link-local/metadata unless the allowlist entry itself targets it.
            net_is_link_local = (
                net.subnet_of(_LINK_LOCAL_V4)
                if isinstance(net, ipaddress.IPv4Network)
                else net.subnet_of(_LINK_LOCAL_V6)
            )
            if not is_link_local or net_is_link_local:
                return True

    return False


def _parse_and_check_url_syntax(
    url: str,
    *,
    allowed_private_endpoints: Sequence[str] = (),
) -> tuple[str, str, int]:
    """Validate URL scheme and host syntax and return (scheme, hostname, port)."""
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

    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise SSRFBlockedError("Invalid port in URL.") from exc

    lowered = _normalize_host(hostname)
    is_local_name = (
        lowered == "localhost" or lowered.endswith(".localhost") or lowered.endswith(".local")
    )
    if is_local_name and not _host_matches_allowlist(
        scheme=scheme,
        hostname=hostname,
        port=port,
        allowed_entries=allowed_private_endpoints,
    ):
        raise SSRFBlockedError(f"Disallowed local hostname: {hostname!r}")

    return scheme, hostname, port


def _filter_and_validate_ips(
    *,
    scheme: str | None,
    hostname: str,
    port: int,
    candidate_ips: Sequence[str],
    allowed_private_endpoints: Sequence[str],
) -> list[str]:
    if not candidate_ips:
        raise SSRFBlockedError(f"Hostname {hostname!r} did not resolve to any IP addresses.")

    validated: list[str] = []
    for ip_str in candidate_ips:
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError as exc:
            raise SSRFBlockedError(f"Invalid resolved IP address: {ip_str!r}") from exc

        if is_ip_blocked(ip_obj) and not is_private_endpoint_allowed(
            scheme=scheme,
            hostname=hostname,
            port=port,
            ip_obj=ip_obj,
            allowed_entries=allowed_private_endpoints,
        ):
            raise SSRFBlockedError(
                f"Hostname {hostname!r} resolved to blocked IP address {ip_obj}."
            )
        normalized_ip = str(ip_obj)
        if normalized_ip not in validated:
            validated.append(normalized_ip)
    return validated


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


def default_sync_dns_resolver(hostname: str, port: int) -> list[str]:
    """Resolve a hostname synchronously using socket.getaddrinfo."""
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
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
    allowed_private_endpoints: Sequence[str] = (),
) -> list[str]:
    """Validate URL syntax, resolve DNS, and ensure every resolved IP satisfies outbound policy."""
    scheme, hostname, port = _parse_and_check_url_syntax(
        url,
        allowed_private_endpoints=allowed_private_endpoints,
    )

    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        return _filter_and_validate_ips(
            scheme=scheme,
            hostname=hostname,
            port=port,
            candidate_ips=[str(ip_literal)],
            allowed_private_endpoints=allowed_private_endpoints,
        )

    resolve = resolver or default_dns_resolver
    resolved_ips = await resolve(hostname, port)
    return _filter_and_validate_ips(
        scheme=scheme,
        hostname=hostname,
        port=port,
        candidate_ips=resolved_ips,
        allowed_private_endpoints=allowed_private_endpoints,
    )


def validate_url_sync(
    url: str,
    *,
    resolver: SyncResolverFn | None = None,
    allowed_private_endpoints: Sequence[str] = (),
) -> list[str]:
    """Synchronous URL validator returning validated IP strings."""
    scheme, hostname, port = _parse_and_check_url_syntax(
        url,
        allowed_private_endpoints=allowed_private_endpoints,
    )

    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        return _filter_and_validate_ips(
            scheme=scheme,
            hostname=hostname,
            port=port,
            candidate_ips=[str(ip_literal)],
            allowed_private_endpoints=allowed_private_endpoints,
        )

    resolve = resolver or default_sync_dns_resolver
    resolved_ips = resolve(hostname, port)
    return _filter_and_validate_ips(
        scheme=scheme,
        hostname=hostname,
        port=port,
        candidate_ips=resolved_ips,
        allowed_private_endpoints=allowed_private_endpoints,
    )


async def validate_llm_base_url(
    url: str,
    *,
    allowed_private_endpoints: Sequence[str] = (),
    resolver: ResolverFn | None = None,
) -> list[str]:
    """Validate a custom LLM base URL against the outbound SSRF policy & operator allowlist."""
    return await validate_url(
        url,
        resolver=resolver,
        allowed_private_endpoints=allowed_private_endpoints,
    )


async def _validate_host_port_async(
    hostname: str,
    port: int,
    *,
    resolver: ResolverFn | None,
    allowed_private_endpoints: Sequence[str],
) -> list[str]:
    scheme_guess = "https" if port == 443 else "http"
    lowered = _normalize_host(hostname)
    if (
        lowered == "localhost" or lowered.endswith(".localhost") or lowered.endswith(".local")
    ) and not _host_matches_allowlist(
        scheme=scheme_guess,
        hostname=hostname,
        port=port,
        allowed_entries=allowed_private_endpoints,
    ):
        raise SSRFBlockedError(f"Disallowed local hostname: {hostname!r}")

    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    candidates = (
        [str(ip_literal)]
        if ip_literal is not None
        else await (resolver or default_dns_resolver)(hostname, port)
    )
    return _filter_and_validate_ips(
        scheme=scheme_guess,
        hostname=hostname,
        port=port,
        candidate_ips=candidates,
        allowed_private_endpoints=allowed_private_endpoints,
    )


def _validate_host_port_sync(
    hostname: str,
    port: int,
    *,
    resolver: SyncResolverFn | None,
    allowed_private_endpoints: Sequence[str],
) -> list[str]:
    scheme_guess = "https" if port == 443 else "http"
    lowered = _normalize_host(hostname)
    if (
        lowered == "localhost" or lowered.endswith(".localhost") or lowered.endswith(".local")
    ) and not _host_matches_allowlist(
        scheme=scheme_guess,
        hostname=hostname,
        port=port,
        allowed_entries=allowed_private_endpoints,
    ):
        raise SSRFBlockedError(f"Disallowed local hostname: {hostname!r}")

    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    candidates = (
        [str(ip_literal)]
        if ip_literal is not None
        else (resolver or default_sync_dns_resolver)(hostname, port)
    )
    return _filter_and_validate_ips(
        scheme=scheme_guess,
        hostname=hostname,
        port=port,
        candidate_ips=candidates,
        allowed_private_endpoints=allowed_private_endpoints,
    )


def _url_key(url: httpx.URL) -> tuple[str, int]:
    scheme = url.scheme.lower()
    port = url.port or (443 if scheme == "https" else 80)
    return (_normalize_host(url.host), port)


class SSRFAsyncNetworkBackend(httpcore.AsyncNetworkBackend):
    """httpcore async backend that dials only SSRF-validated IP addresses."""

    def __init__(
        self,
        *,
        inner: httpcore.AsyncNetworkBackend | None = None,
        resolver: ResolverFn | None = None,
        allowed_private_endpoints: Sequence[str] = (),
    ) -> None:
        from httpcore._backends.auto import AutoBackend

        self._inner = inner or AutoBackend()
        self._resolver = resolver
        self._allowed = tuple(allowed_private_endpoints)

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore ABC signature
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        key = (_normalize_host(host), port)
        pinned = _PINNED_IPS_VAR.get()
        if pinned and key in pinned:
            validated_ips = pinned[key]
        else:
            effective_allowed = self._allowed or get_active_allowed_private_endpoints()
            validated_ips = await _validate_host_port_async(
                host,
                port,
                resolver=self._resolver or _ACTIVE_RESOLVER_VAR.get(),
                allowed_private_endpoints=effective_allowed,
            )

        last_exc: Exception | None = None
        for ip_str in validated_ips:
            try:
                return await self._inner.connect_tcp(
                    host=ip_str,
                    port=port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (OSError, httpcore.ConnectError) as exc:
                last_exc = exc
        assert last_exc is not None
        raise last_exc

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore ABC signature
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        del path, timeout, socket_options
        raise SSRFBlockedError("Unix domain sockets are disabled by SSRF policy.")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class SSRFSyncNetworkBackend(httpcore.NetworkBackend):
    """httpcore sync backend that dials only SSRF-validated IP addresses."""

    def __init__(
        self,
        *,
        inner: httpcore.NetworkBackend | None = None,
        resolver: SyncResolverFn | None = None,
        allowed_private_endpoints: Sequence[str] = (),
    ) -> None:
        from httpcore._backends.sync import SyncBackend

        self._inner = inner or SyncBackend()
        self._resolver = resolver
        self._allowed = tuple(allowed_private_endpoints)

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        key = (_normalize_host(host), port)
        pinned = _PINNED_IPS_VAR.get()
        if pinned and key in pinned:
            validated_ips = pinned[key]
        else:
            effective_allowed = self._allowed or get_active_allowed_private_endpoints()
            validated_ips = _validate_host_port_sync(
                host,
                port,
                resolver=self._resolver,
                allowed_private_endpoints=effective_allowed,
            )

        last_exc: Exception | None = None
        for ip_str in validated_ips:
            try:
                return self._inner.connect_tcp(
                    host=ip_str,
                    port=port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (OSError, httpcore.ConnectError) as exc:
                last_exc = exc
        assert last_exc is not None
        raise last_exc

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        del path, timeout, socket_options
        raise SSRFBlockedError("Unix domain sockets are disabled by SSRF policy.")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


class SSRFAsyncHTTPTransport(httpx.AsyncHTTPTransport):
    """Async HTTPX transport that pins every request/redirect hop to validated IPs."""

    def __init__(
        self,
        *,
        resolver: ResolverFn | None = None,
        allowed_private_endpoints: Sequence[str] = (),
        network_backend: httpcore.AsyncNetworkBackend | None = None,
        verify: Any = True,
        cert: Any = None,
        trust_env: bool = True,
        http1: bool = True,
        http2: bool = False,
        limits: httpx.Limits = httpx.Limits(max_connections=100, max_keepalive_connections=20),
        local_address: str | None = None,
        retries: int = 0,
        socket_options: Any = None,
    ) -> None:
        super().__init__(
            verify=verify,
            cert=cert,
            trust_env=trust_env,
            http1=http1,
            http2=http2,
            limits=limits,
            local_address=local_address,
            retries=retries,
            socket_options=socket_options,
        )
        self._resolver = resolver
        self._allowed = tuple(allowed_private_endpoints)
        ssl_context = httpx.create_ssl_context(verify=verify, cert=cert, trust_env=trust_env)
        backend = SSRFAsyncNetworkBackend(
            inner=network_backend,
            resolver=resolver,
            allowed_private_endpoints=self._allowed,
        )
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            http1=http1,
            http2=http2,
            local_address=local_address,
            retries=retries,
            socket_options=socket_options,
            network_backend=backend,
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        effective_allowed = self._allowed or get_active_allowed_private_endpoints()
        effective_resolver = self._resolver or _ACTIVE_RESOLVER_VAR.get()
        key = _url_key(request.url)
        existing_pinned = _PINNED_IPS_VAR.get()
        if existing_pinned and key in existing_pinned and not effective_allowed:
            pinned_map = existing_pinned
        else:
            validated_ips = await validate_url(
                str(request.url),
                resolver=effective_resolver,
                allowed_private_endpoints=effective_allowed,
            )
            pinned_map = {**(existing_pinned or {}), key: validated_ips}

        token = _PINNED_IPS_VAR.set(pinned_map)
        try:
            return await super().handle_async_request(request)
        finally:
            _PINNED_IPS_VAR.reset(token)


class SSRFSyncHTTPTransport(httpx.HTTPTransport):
    """Sync HTTPX transport that pins every request/redirect hop to validated IPs."""

    def __init__(
        self,
        *,
        resolver: SyncResolverFn | None = None,
        allowed_private_endpoints: Sequence[str] = (),
        network_backend: httpcore.NetworkBackend | None = None,
        verify: Any = True,
        cert: Any = None,
        trust_env: bool = True,
        http1: bool = True,
        http2: bool = False,
        limits: httpx.Limits = httpx.Limits(max_connections=100, max_keepalive_connections=20),
        local_address: str | None = None,
        retries: int = 0,
        socket_options: Any = None,
    ) -> None:
        super().__init__(
            verify=verify,
            cert=cert,
            trust_env=trust_env,
            http1=http1,
            http2=http2,
            limits=limits,
            local_address=local_address,
            retries=retries,
            socket_options=socket_options,
        )
        self._resolver = resolver
        self._allowed = tuple(allowed_private_endpoints)
        ssl_context = httpx.create_ssl_context(verify=verify, cert=cert, trust_env=trust_env)
        backend = SSRFSyncNetworkBackend(
            inner=network_backend,
            resolver=resolver,
            allowed_private_endpoints=self._allowed,
        )
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl_context,
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            http1=http1,
            http2=http2,
            local_address=local_address,
            retries=retries,
            socket_options=socket_options,
            network_backend=backend,
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        effective_allowed = self._allowed or get_active_allowed_private_endpoints()
        key = _url_key(request.url)
        existing_pinned = _PINNED_IPS_VAR.get()
        if existing_pinned and key in existing_pinned and not effective_allowed:
            pinned_map = existing_pinned
        else:
            validated_ips = validate_url_sync(
                str(request.url),
                resolver=self._resolver,
                allowed_private_endpoints=effective_allowed,
            )
            pinned_map = {**(existing_pinned or {}), key: validated_ips}

        token = _PINNED_IPS_VAR.set(pinned_map)
        try:
            return super().handle_request(request)
        finally:
            _PINNED_IPS_VAR.reset(token)


async def safe_fetch(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout_seconds: float = 15.0,
    max_redirects: int = 5,
    max_bytes: int = 10 * 1024 * 1024,
    client: httpx.AsyncClient | None = None,
    resolver: ResolverFn | None = None,
    allowed_private_endpoints: Sequence[str] = (),
) -> httpx.Response:
    """Fetch a URL via HTTP GET using IP-pinned SSRF enforcement on every redirect hop."""
    current_url = url.strip()
    owns_client = client is None
    http_client = client or httpx.AsyncClient(
        timeout=httpx.Timeout(timeout_seconds),
        follow_redirects=False,
        transport=SSRFAsyncHTTPTransport(
            resolver=resolver,
            allowed_private_endpoints=allowed_private_endpoints,
        ),
    )

    try:
        for _hop in range(max_redirects + 1):
            validated_ips = await validate_url(
                current_url,
                resolver=resolver,
                allowed_private_endpoints=allowed_private_endpoints,
            )
            parsed = urlsplit(current_url)
            scheme = parsed.scheme.lower()
            port = parsed.port or (443 if scheme == "https" else 80)
            key = (_normalize_host(parsed.hostname or ""), port)

            # Pin the validated IPs for this exact hop across the transport boundary.
            token = _PINNED_IPS_VAR.set({key: validated_ips})
            try:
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
                        if k.lower()
                        not in {"content-encoding", "content-length", "transfer-encoding"}
                    )
                    return httpx.Response(
                        status_code=response.status_code,
                        headers=cleaned_headers,
                        content=content,
                        request=response.request,
                    )
            finally:
                _PINNED_IPS_VAR.reset(token)

        raise SSRFBlockedError(f"Too many redirects (>{max_redirects}) fetching {url!r}.")
    finally:
        if owns_client:
            await http_client.aclose()

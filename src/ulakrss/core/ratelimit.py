"""Bounded in-memory sliding-window rate limiter for sensitive auth endpoints."""

from __future__ import annotations

import math
import time
from collections import deque

from fastapi import HTTPException, Request, status

from ulakrss.config import Settings
from ulakrss.core.security import extract_client_ip


class SlidingWindowRateLimiter:
    """Per-key sliding-window rate limiter with bounded key cardinality (no Redis)."""

    def __init__(self, *, max_keys: int = 10_000) -> None:
        self._max_keys = max(1, max_keys)
        self._buckets: dict[str, deque[float]] = {}

    def _prune_bucket(self, bucket: deque[float], *, cutoff: float) -> None:
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def _evict_if_needed(self, *, cutoff: float) -> None:
        if len(self._buckets) < self._max_keys:
            return
        empty_keys: list[str] = []
        for key, bucket in self._buckets.items():
            self._prune_bucket(bucket, cutoff=cutoff)
            if not bucket:
                empty_keys.append(key)
        for key in empty_keys:
            self._buckets.pop(key, None)

        # If still at capacity, evict oldest-seen key to guarantee bounded memory.
        while len(self._buckets) >= self._max_keys:
            oldest_key = next(iter(self._buckets))
            self._buckets.pop(oldest_key, None)

    def check_and_record(
        self,
        key: str,
        *,
        max_attempts: int,
        window_seconds: int,
        now: float | None = None,
    ) -> tuple[bool, int]:
        """Record an attempt if under limit; return ``(allowed, retry_after_seconds)``."""
        if max_attempts <= 0 or window_seconds <= 0:
            return True, 0

        current = time.monotonic() if now is None else now
        cutoff = current - window_seconds

        bucket = self._buckets.get(key)
        if bucket is None:
            self._evict_if_needed(cutoff=cutoff)
            bucket = deque()
            self._buckets[key] = bucket
        else:
            self._prune_bucket(bucket, cutoff=cutoff)

        if len(bucket) >= max_attempts:
            retry_after = max(1, math.ceil((bucket[0] + window_seconds) - current))
            return False, retry_after

        bucket.append(current)
        return True, 0

    def reset(self, key: str | None = None) -> None:
        """Clear a single key's bucket or all buckets."""
        if key is None:
            self._buckets.clear()
        else:
            self._buckets.pop(key, None)


def get_auth_rate_limiter(request: Request) -> SlidingWindowRateLimiter:
    """Return the per-app SlidingWindowRateLimiter attached to FastAPI app state."""
    limiter = getattr(request.app.state, "auth_rate_limiter", None)
    if limiter is None:
        limiter = SlidingWindowRateLimiter()
        request.app.state.auth_rate_limiter = limiter
    return limiter


def enforce_auth_rate_limit(
    request: Request,
    *,
    scope: str,
    settings: Settings,
) -> tuple[SlidingWindowRateLimiter, str]:
    """Enforce per-IP rate limiting for an auth scope, raising HTTP 429 on excess attempts."""
    peer_host = request.client.host if request.client else None
    client_ip = (
        extract_client_ip(
            peer_host=peer_host,
            x_forwarded_for=request.headers.get("x-forwarded-for"),
            trusted_proxies=settings.trusted_proxy_ip_entries,
        )
        or "unknown"
    )
    bucket_key = f"{scope}:{client_ip}"
    limiter = get_auth_rate_limiter(request)
    allowed, retry_after = limiter.check_and_record(
        bucket_key,
        max_attempts=settings.auth_rate_limit_max_attempts,
        window_seconds=settings.auth_rate_limit_window_seconds,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many authentication attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    return limiter, bucket_key

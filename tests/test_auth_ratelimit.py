"""Tests for bounded sliding-window rate limiting on sensitive auth endpoints."""

from __future__ import annotations

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from ulakrss.config import Settings, get_settings
from ulakrss.core.ratelimit import SlidingWindowRateLimiter
from ulakrss.db.session import DatabaseManager, get_db_session
from ulakrss.main import create_app


def test_sliding_window_rate_limiter_unit_window_and_eviction() -> None:
    limiter = SlidingWindowRateLimiter(max_keys=3)

    assert limiter.check_and_record("ip-1", max_attempts=2, window_seconds=60, now=100.0) == (
        True,
        0,
    )
    assert limiter.check_and_record("ip-1", max_attempts=2, window_seconds=60, now=110.0) == (
        True,
        0,
    )
    allowed, retry_after = limiter.check_and_record(
        "ip-1", max_attempts=2, window_seconds=60, now=120.0
    )
    assert allowed is False
    assert retry_after == 40

    # Once the oldest attempt expires past the 60s window, attempts succeed again.
    assert limiter.check_and_record("ip-1", max_attempts=2, window_seconds=60, now=161.0) == (
        True,
        0,
    )

    # Bounded key capacity evicts oldest buckets without unbounded memory growth.
    for i in range(10):
        limiter.check_and_record(f"flood-{i}", max_attempts=5, window_seconds=60, now=200.0)
    assert len(limiter._buckets) <= 3

    # Disabled when max_attempts <= 0
    assert limiter.check_and_record("ip-1", max_attempts=0, window_seconds=60, now=200.0) == (
        True,
        0,
    )


@pytest.mark.asyncio
async def test_admin_login_rate_limited_and_reset_on_success(
    db_manager: DatabaseManager,
) -> None:
    cfg = Settings(
        encryption_key=SecretStr(Fernet.generate_key().decode()),
        session_cookie_secure=False,
        admin_username="rootadmin",
        admin_password=SecretStr("correct-horse-battery-staple"),
        admin_login_allowed_ips="127.0.0.1/32",
        auth_rate_limit_max_attempts=2,
        auth_rate_limit_window_seconds=300,
    )
    app = create_app(settings=cfg)

    async def _override_session():
        async with db_manager.session_factory() as s:
            yield s

    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_db_session] = _override_session

    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 2 bad attempts exhaust the limit (max_attempts=2)
        for _ in range(2):
            resp = await client.post(
                "/api/v1/admin/auth/login",
                json={"username": "rootadmin", "password": "wrong-password"},
            )
            assert resp.status_code == 401

        # 3rd attempt is blocked with 429 + Retry-After header
        blocked = await client.post(
            "/api/v1/admin/auth/login",
            json={"username": "rootadmin", "password": "correct-horse-battery-staple"},
        )
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) >= 1

        # Reset bucket and confirm valid login succeeds & resets its bucket cleanly
        app.state.auth_rate_limiter.reset()
        ok1 = await client.post(
            "/api/v1/admin/auth/login",
            json={"username": "rootadmin", "password": "correct-horse-battery-staple"},
        )
        assert ok1.status_code == 200
        # Because successful login resets the bucket, subsequent valid logins are not throttled
        ok2 = await client.post(
            "/api/v1/admin/auth/login",
            json={"username": "rootadmin", "password": "correct-horse-battery-staple"},
        )
        assert ok2.status_code == 200
        ok3 = await client.post(
            "/api/v1/admin/auth/login",
            json={"username": "rootadmin", "password": "correct-horse-battery-staple"},
        )
        assert ok3.status_code == 200


@pytest.mark.asyncio
async def test_mobile_refresh_rate_limited_per_client_ip(
    db_manager: DatabaseManager,
) -> None:
    cfg = Settings(
        encryption_key=SecretStr(Fernet.generate_key().decode()),
        session_cookie_secure=False,
        auth_rate_limit_max_attempts=2,
        auth_rate_limit_window_seconds=300,
    )
    app = create_app(settings=cfg)

    async def _override_session():
        async with db_manager.session_factory() as s:
            yield s

    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_db_session] = _override_session

    transport = httpx.ASGITransport(app=app, client=("198.51.100.42", 41234))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        for _ in range(2):
            resp = await client.post(
                "/api/v1/auth/mobile/refresh",
                json={"refresh_token": "not-a-valid-token"},
            )
            assert resp.status_code == 401

        blocked = await client.post(
            "/api/v1/auth/mobile/refresh",
            json={"refresh_token": "not-a-valid-token"},
        )
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) >= 1

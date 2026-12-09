"""Tests for IP-restricted local main_admin login and max-1 OIDC admin delegation."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
from cryptography.fernet import Fernet
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import make_session_headers
from ulakrss.config import Settings, get_settings
from ulakrss.core.security import (
    extract_client_ip,
    hash_password,
    is_ip_in_allowlist,
    verify_password,
)
from ulakrss.db.models import User, utcnow
from ulakrss.db.session import DatabaseManager, get_db_session
from ulakrss.main import create_app


def test_scrypt_password_hashing_and_ip_allowlist_helpers() -> None:
    hashed = hash_password("correct-horse-battery-staple")
    assert hashed.startswith("scrypt$")
    assert verify_password("correct-horse-battery-staple", hashed) is True
    assert verify_password("wrong-password", hashed) is False
    assert verify_password("x", "invalid-format") is False

    assert is_ip_in_allowlist("127.0.0.1", ["127.0.0.1/32", "::1/128"]) is True
    assert is_ip_in_allowlist("::ffff:127.0.0.1", ["127.0.0.1/32"]) is True
    assert is_ip_in_allowlist("192.168.1.55", ["192.168.1.0/24"]) is True
    assert is_ip_in_allowlist("203.0.113.50", ["127.0.0.1/32", "192.168.1.0/24"]) is False

    # Untrusted peer cannot spoof X-Forwarded-For
    assert (
        extract_client_ip(
            peer_host="203.0.113.50",
            x_forwarded_for="127.0.0.1",
            trusted_proxies=["10.0.0.10/32"],
        )
        == "203.0.113.50"
    )
    # Trusted proxy forwards real client IP
    assert (
        extract_client_ip(
            peer_host="10.0.0.10",
            x_forwarded_for="192.168.1.42, 10.0.0.10",
            trusted_proxies=["10.0.0.10/32"],
        )
        == "192.168.1.42"
    )


def _make_admin_app(settings: Settings, db_manager: DatabaseManager) -> FastAPI:
    application = create_app(
        settings,
        session_factory_getter=lambda: db_manager.session_factory,
    )

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with db_manager.session_factory() as s:
            yield s

    application.dependency_overrides[get_settings] = lambda: settings
    application.dependency_overrides[get_db_session] = _override_session
    return application


async def test_admin_login_ip_restriction_xff_spoofing_and_session(
    tmp_path,
    db_manager: DatabaseManager,
    test_settings: Settings,
) -> None:
    del tmp_path
    admin_settings = test_settings.model_copy(
        update={
            "admin_username": "rootadmin",
            "admin_password": SecretStr("super-strong-admin-pass"),
            "admin_login_allowed_ips": "192.168.10.0/24",
            "trusted_proxy_ips": "10.0.0.5/32",
            "encryption_key": SecretStr(Fernet.generate_key().decode("ascii")),
        }
    )
    admin_app = _make_admin_app(admin_settings, db_manager)

    # 1. Disallowed direct peer (default httpx ASGITransport client is 127.0.0.1) -> 403
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=admin_app, client=("203.0.113.99", 12345)),
        base_url="http://testserver",
    ) as untrusted_client:
        blocked = await untrusted_client.post(
            "/api/v1/admin/auth/login",
            json={"username": "rootadmin", "password": "super-strong-admin-pass"},
            headers={"X-Forwarded-For": "192.168.10.5"},
        )
        assert blocked.status_code == 403

    # 2. Trusted proxy forwarding allowlisted IP -> wrong password gets 401, valid gets 200 + cookie
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=admin_app, client=("10.0.0.5", 443)),
        base_url="http://testserver",
    ) as proxy_client:
        bad_pw = await proxy_client.post(
            "/api/v1/admin/auth/login",
            json={"username": "rootadmin", "password": "wrong"},
            headers={"X-Forwarded-For": "192.168.10.25"},
        )
        assert bad_pw.status_code == 401

        ok = await proxy_client.post(
            "/api/v1/admin/auth/login",
            json={"username": "rootadmin", "password": "super-strong-admin-pass"},
            headers={"X-Forwarded-For": "192.168.10.25"},
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["role"] == "main_admin"
        assert body["display_name"] == "rootadmin"
        assert body["last_login_at"] is not None
        assert admin_settings.session_cookie_name in proxy_client.cookies

        # Session cookie authenticates /api/v1/auth/me
        me = await proxy_client.get("/api/v1/auth/me")
        assert me.status_code == 200
        assert me.json()["role"] == "main_admin"

    # Verify stored password_hash in DB is scrypt (never plaintext)
    async with db_manager.session_factory() as session:
        stored = (
            await session.execute(select(User).where(User.oidc_issuer == "local://admin"))
        ).scalar_one()
        assert stored.password_hash is not None
        assert stored.password_hash.startswith("scrypt$")
        assert "super-strong-admin-pass" not in stored.password_hash


async def test_main_admin_delegation_requires_login_and_enforces_max_one(
    client: httpx.AsyncClient,
    test_settings: Settings,
    db_session: AsyncSession,
) -> None:
    now = utcnow()
    main_admin = User(
        oidc_issuer="local://admin",
        oidc_sub="admin",
        display_name="Main Admin",
        role="main_admin",
        last_login_at=now,
    )
    user_never_logged_in = User(
        oidc_issuer="https://idp.example.com",
        oidc_sub="never-1",
        email="never@example.com",
        display_name="Never Logged In",
        role="user",
        last_login_at=None,
    )
    user_a = User(
        oidc_issuer="https://idp.example.com",
        oidc_sub="user-a",
        email="usera@example.com",
        display_name="User A",
        role="user",
        last_login_at=now,
    )
    user_b = User(
        oidc_issuer="https://idp.example.com",
        oidc_sub="user-b",
        email="userb@example.com",
        display_name="User B",
        role="user",
        last_login_at=now,
    )
    db_session.add_all([main_admin, user_never_logged_in, user_a, user_b])
    await db_session.commit()
    for u in (main_admin, user_never_logged_in, user_a, user_b):
        await db_session.refresh(u)

    main_headers = make_session_headers(test_settings, main_admin)
    user_a_headers = make_session_headers(test_settings, user_a)

    # 1. Regular user cannot view /admin/users or delegate admin
    assert (await client.get("/api/v1/admin/users", headers=user_a_headers)).status_code == 403
    assert (
        await client.post(
            f"/api/v1/admin/users/{user_b.id}/delegate-admin", headers=user_a_headers
        )
    ).status_code == 403

    # 2. Main admin sees all users with accurate has_logged_in flags
    users_resp = await client.get("/api/v1/admin/users", headers=main_headers)
    assert users_resp.status_code == 200
    listing = users_resp.json()
    assert listing["delegated_admin_id"] is None
    assert listing["max_delegated_admins"] == 1
    by_email = {u["email"]: u for u in listing["users"]}
    assert by_email["never@example.com"]["has_logged_in"] is False
    assert by_email["usera@example.com"]["has_logged_in"] is True

    # 3. Cannot delegate admin to a user who has never logged in -> 400
    never_resp = await client.post(
        f"/api/v1/admin/users/{user_never_logged_in.id}/delegate-admin",
        headers=main_headers,
    )
    assert never_resp.status_code == 400

    # 4. Main admin delegates admin role to User A -> 200
    del_a = await client.post(
        f"/api/v1/admin/users/{user_a.id}/delegate-admin",
        headers=main_headers,
    )
    assert del_a.status_code == 200
    assert del_a.json()["role"] == "admin"

    # 5. Delegated admin User A can now access GET /admin/users,
    #    but CANNOT delegate or revoke admin roles (main_admin only) -> 403
    assert (await client.get("/api/v1/admin/users", headers=user_a_headers)).status_code == 200
    assert (
        await client.post(
            f"/api/v1/admin/users/{user_b.id}/delegate-admin", headers=user_a_headers
        )
    ).status_code == 403
    assert (
        await client.delete(
            f"/api/v1/admin/users/{user_a.id}/delegate-admin", headers=user_a_headers
        )
    ).status_code == 403

    # 6. Assigning a SECOND delegated admin (User B) is blocked with 409 Conflict
    del_b_conflict = await client.post(
        f"/api/v1/admin/users/{user_b.id}/delegate-admin",
        headers=main_headers,
    )
    assert del_b_conflict.status_code == 409

    # 7. Main admin cannot revoke themselves -> 400
    assert (
        await client.delete(
            f"/api/v1/admin/users/{main_admin.id}/delegate-admin",
            headers=main_headers,
        )
    ).status_code == 400

    # 8. Main admin revokes User A, then delegates to User B -> succeeds!
    rev_a = await client.delete(
        f"/api/v1/admin/users/{user_a.id}/delegate-admin",
        headers=main_headers,
    )
    assert rev_a.status_code == 200
    assert rev_a.json()["role"] == "user"

    del_b_ok = await client.post(
        f"/api/v1/admin/users/{user_b.id}/delegate-admin",
        headers=main_headers,
    )
    assert del_b_ok.status_code == 200
    assert del_b_ok.json()["role"] == "admin"

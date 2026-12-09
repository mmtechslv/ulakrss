"""Tests for OIDC PKCE + JIT provisioning, session cookies, and PAT auth."""

from __future__ import annotations

import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import make_session_headers
from ulakrss.api.v1.auth import get_oidc_client
from ulakrss.auth.oidc import OIDCClient
from ulakrss.config import Settings
from ulakrss.db.models import User


def _build_mock_oidc_client(settings: Settings) -> tuple[OIDCClient, dict[str, str]]:
    """Create an OIDCClient backed by an in-memory RS256 mock Identity Provider."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk["kid"] = "test-kid-1"
    public_jwk["use"] = "sig"
    public_jwk["alg"] = "RS256"

    state_store: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": "https://idp.example.com",
                    "authorization_endpoint": "https://idp.example.com/authorize",
                    "token_endpoint": "https://idp.example.com/token",
                    "jwks_uri": "https://idp.example.com/jwks",
                },
            )
        if request.url.path == "/jwks":
            return httpx.Response(200, json={"keys": [public_jwk]})
        if request.url.path == "/token":
            now = int(time.time())
            id_token = jwt.encode(
                {
                    "iss": "https://idp.example.com",
                    "sub": "oidc-user-42",
                    "aud": settings.oidc_client_id,
                    "exp": now + 300,
                    "iat": now,
                    "nonce": state_store["nonce"],
                    "email": "ada@example.com",
                    "name": "Ada Lovelace",
                },
                private_key,
                algorithm="RS256",
                headers={"kid": "test-kid-1"},
            )
            return httpx.Response(
                200,
                json={"access_token": "idp-access", "id_token": id_token, "token_type": "Bearer"},
            )
        return httpx.Response(404)

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OIDCClient(settings, http_client=mock_http), state_store


async def test_oidc_pkce_login_and_jit_provisioning(
    app: FastAPI,
    client: httpx.AsyncClient,
    test_settings: Settings,
    db_session: AsyncSession,
) -> None:
    oidc_client, state_store = _build_mock_oidc_client(test_settings)
    app.dependency_overrides[get_oidc_client] = lambda: oidc_client

    # 1. Start login
    login_resp = await client.get("/api/v1/auth/oidc/login", follow_redirects=False)
    assert login_resp.status_code == 302
    location = login_resp.headers["location"]
    parsed = urlparse(location)
    params = parse_qs(parsed.query)
    assert parsed.netloc == "idp.example.com"
    assert params["code_challenge_method"] == ["S256"]
    assert "code_challenge" in params

    state = params["state"][0]
    state_store["nonce"] = params["nonce"][0]

    # 2. Complete callback
    cb_resp = await client.get(
        "/api/v1/auth/oidc/callback",
        params={"code": "mock-auth-code", "state": state},
        follow_redirects=False,
    )
    assert cb_resp.status_code == 302
    assert test_settings.session_cookie_name in client.cookies

    # 3. Verify /me works with session cookie
    me_resp = await client.get("/api/v1/auth/me")
    assert me_resp.status_code == 200
    me_data = me_resp.json()
    assert me_data["email"] == "ada@example.com"
    assert me_data["display_name"] == "Ada Lovelace"

    # 4. Logging in a second time should reuse the same user (JIT idempotency)
    login2 = await client.get("/api/v1/auth/oidc/login", follow_redirects=False)
    params2 = parse_qs(urlparse(login2.headers["location"]).query)
    state_store["nonce"] = params2["nonce"][0]
    cb2 = await client.get(
        "/api/v1/auth/oidc/callback",
        params={"code": "mock-auth-code-2", "state": params2["state"][0]},
        follow_redirects=False,
    )
    assert cb2.status_code == 302

    user_count = (await db_session.execute(select(func.count(User.id)))).scalar_one()
    assert user_count == 1

    # 5. Logout clears session
    logout_resp = await client.post("/api/v1/auth/logout")
    assert logout_resp.status_code == 204
    assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_pat_lifecycle_and_scope_enforcement(
    client: httpx.AsyncClient,
    test_settings: Settings,
    alice: User,
) -> None:
    session_headers = make_session_headers(test_settings, alice)

    # Create a read-only PAT
    create_resp = await client.post(
        "/api/v1/auth/tokens",
        json={"name": "MCP Read Only", "scopes": ["feeds:read"], "expires_in_days": 30},
        headers=session_headers,
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    raw_pat = created["token"]
    token_id = created["id"]
    assert raw_pat.startswith("ulak_")

    # Clear cookies so only Bearer PAT is used
    client.cookies.clear()
    pat_headers = {"Authorization": f"Bearer {raw_pat}"}

    # Allowed: /auth/me and GET /subscriptions (feeds:read)
    assert (await client.get("/api/v1/auth/me", headers=pat_headers)).status_code == 200
    assert (await client.get("/api/v1/subscriptions", headers=pat_headers)).status_code == 200

    # Forbidden: POST /subscriptions requires feeds:write
    write_resp = await client.post(
        "/api/v1/subscriptions",
        json={"url": "https://news.example.com/rss.xml"},
        headers=pat_headers,
    )
    assert write_resp.status_code == 403

    # Listing tokens updates last_used_at and never exposes raw token
    list_resp = await client.get("/api/v1/auth/tokens", headers=session_headers)
    assert list_resp.status_code == 200
    tokens = list_resp.json()
    assert len(tokens) == 1
    assert "token" not in tokens[0]
    assert tokens[0]["last_used_at"] is not None

    # Revoke PAT -> subsequent requests fail with 401
    del_resp = await client.delete(f"/api/v1/auth/tokens/{token_id}", headers=session_headers)
    assert del_resp.status_code == 204
    assert (await client.get("/api/v1/auth/me", headers=pat_headers)).status_code == 401

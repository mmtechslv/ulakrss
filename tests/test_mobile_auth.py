"""Tests for Flutter/mobile OIDC PKCE exchange, JWT auth, rotating refresh tokens, & OpenAPI 3.1."""

from __future__ import annotations

import httpx
from fastapi import FastAPI

from tests.test_auth import _build_mock_oidc_client
from ulakrss.api.v1.auth import get_oidc_client
from ulakrss.config import Settings
from ulakrss.core.security import generate_pkce_pair


async def test_mobile_oidc_pkce_jwt_rotation_and_replay_detection(
    app: FastAPI,
    client: httpx.AsyncClient,
    test_settings: Settings,
) -> None:
    oidc_client, state_store = _build_mock_oidc_client(test_settings)
    app.dependency_overrides[get_oidc_client] = lambda: oidc_client
    state_store["nonce"] = "mobile-nonce-123"
    verifier, _ = generate_pkce_pair()

    # 1. Disallowed deep-link redirect_uri is rejected
    bad_redir = await client.post(
        "/api/v1/auth/mobile/oidc/exchange",
        json={
            "code": "auth-code-1",
            "code_verifier": verifier,
            "redirect_uri": "https://evil.example.com/callback",
            "nonce": "mobile-nonce-123",
        },
    )
    assert bad_redir.status_code == 400

    # 2. Valid deep-link PKCE exchange issues JWT access token + rotating refresh token
    exchange = await client.post(
        "/api/v1/auth/mobile/oidc/exchange",
        json={
            "code": "auth-code-1",
            "code_verifier": verifier,
            "redirect_uri": "ulakrss://auth/callback",
            "nonce": "mobile-nonce-123",
        },
    )
    assert exchange.status_code == 200
    pair1 = exchange.json()
    assert pair1["token_type"] == "bearer"
    assert pair1["expires_in"] == test_settings.jwt_access_ttl_seconds
    assert pair1["user"]["email"] == "ada@example.com"
    access1 = pair1["access_token"]
    refresh1 = pair1["refresh_token"]

    # 3. Short-lived JWT works as Authorization: Bearer across protected endpoints
    me_resp = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access1}"})
    assert me_resp.status_code == 200
    assert me_resp.json()["email"] == "ada@example.com"

    # 4. Rotating refresh token issues new pair and invalidates old refresh token
    rotate = await client.post(
        "/api/v1/auth/mobile/refresh",
        json={"refresh_token": refresh1},
    )
    assert rotate.status_code == 200
    pair2 = rotate.json()
    refresh2 = pair2["refresh_token"]
    assert refresh2 != refresh1

    # 5. Replay of already-rotated refresh1 triggers family revocation -> 401
    replay = await client.post(
        "/api/v1/auth/mobile/refresh",
        json={"refresh_token": refresh1},
    )
    assert replay.status_code == 401
    assert "reuse" in replay.json()["detail"].lower()

    # Subsequent use of refresh2 in the compromised family is also rejected -> 401
    compromised = await client.post(
        "/api/v1/auth/mobile/refresh",
        json={"refresh_token": refresh2},
    )
    assert compromised.status_code == 401

    # 6. Fresh login + mobile logout revokes the refresh token cleanly
    exchange2 = await client.post(
        "/api/v1/auth/mobile/oidc/exchange",
        json={
            "code": "auth-code-2",
            "code_verifier": verifier,
            "redirect_uri": "ulakrss://auth/callback",
            "nonce": "mobile-nonce-123",
        },
    )
    assert exchange2.status_code == 200
    fresh_refresh = exchange2.json()["refresh_token"]

    logout_resp = await client.post(
        "/api/v1/auth/mobile/logout",
        json={"refresh_token": fresh_refresh},
    )
    assert logout_resp.status_code == 204
    assert (
        await client.post("/api/v1/auth/mobile/refresh", json={"refresh_token": fresh_refresh})
    ).status_code == 401


async def test_openapi_31_contract_is_valid_for_flutter_generation(
    client: httpx.AsyncClient,
) -> None:
    resp = await client.get("/openapi.json")
    assert resp.status_code == 200
    spec = resp.json()
    assert spec["openapi"].startswith("3.1")
    paths = spec["paths"]
    for required_path in (
        "/api/v1/health",
        "/api/v1/auth/mobile/oidc/exchange",
        "/api/v1/auth/mobile/refresh",
        "/api/v1/subscriptions",
        "/api/v1/entries",
        "/api/v1/dashboards",
        "/api/v1/chat/stream",
        "/api/v1/entries/{entry_id}/archive",
    ):
        assert required_path in paths

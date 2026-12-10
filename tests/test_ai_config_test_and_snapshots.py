"""Tests for BYOK AI connection test, snapshot deletion, and OpenAPI export script."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from fastapi import FastAPI
from scripts.export_openapi import export_openapi
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import make_session_headers
from ulakrss.api.v1.ai_configs import get_ai_config_llm_client
from ulakrss.config import Settings
from ulakrss.db.models import Dashboard, DashboardSnapshot, User
from ulakrss.schemas.ai import DashboardDigest
from ulakrss.services.ai.llm import ResolvedLLMConfig


class FakeTestLLMClient:
    def __init__(self, *, ok: bool = True, error: str | None = None) -> None:
        self.ok = ok
        self.error = error
        self.last_config: ResolvedLLMConfig | None = None

    async def generate_digest(
        self,
        config: ResolvedLLMConfig,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[DashboardDigest, dict[str, int]]:
        del config, system_prompt, user_prompt
        return DashboardDigest(headline="Empty"), {}

    async def stream_chat(
        self,
        config: ResolvedLLMConfig,
        *,
        messages: list[dict[str, str]],
    ) -> AsyncIterator[str]:
        del config, messages
        yield ""

    async def test_connection(
        self,
        config: ResolvedLLMConfig,
    ) -> tuple[bool, int, str | None]:
        self.last_config = config
        return self.ok, 42, self.error


async def test_ai_config_connection_test_and_user_isolation(
    app: FastAPI,
    client: httpx.AsyncClient,
    test_settings: Settings,
    alice: User,
    bob: User,
) -> None:
    alice_headers = make_session_headers(test_settings, alice)
    bob_headers = make_session_headers(test_settings, bob)

    created = await client.post(
        "/api/v1/ai-configs",
        json={
            "provider": "gemini",
            "model_name": "gemini-2.5-flash",
            "api_key": "secret-gemini-key",
        },
        headers=alice_headers,
    )
    assert created.status_code == 201
    cfg_id = created.json()["id"]

    # Bob cannot test Alice's AI config
    assert (
        await client.post(f"/api/v1/ai-configs/{cfg_id}/test", headers=bob_headers)
    ).status_code == 404

    fake_ok = FakeTestLLMClient(ok=True)
    app.dependency_overrides[get_ai_config_llm_client] = lambda: fake_ok

    res = await client.post(f"/api/v1/ai-configs/{cfg_id}/test", headers=alice_headers)
    assert res.status_code == 200
    body = res.json()
    assert body == {
        "ok": True,
        "model": "gemini/gemini-2.5-flash",
        "latency_ms": 42,
        "error": None,
    }
    assert fake_ok.last_config is not None
    assert fake_ok.last_config.api_key == "secret-gemini-key"
    assert "secret-gemini-key" not in res.text

    # Failure path reports sanitized error without leaking secret
    fake_err = FakeTestLLMClient(ok=False, error="AuthenticationError")
    app.dependency_overrides[get_ai_config_llm_client] = lambda: fake_err
    fail_res = await client.post(f"/api/v1/ai-configs/{cfg_id}/test", headers=alice_headers)
    assert fail_res.status_code == 200
    assert fail_res.json()["ok"] is False
    assert fail_res.json()["error"] == "AuthenticationError"
    assert "secret-gemini-key" not in fail_res.text


async def test_delete_dashboard_snapshot_and_isolation(
    client: httpx.AsyncClient,
    test_settings: Settings,
    db_session: AsyncSession,
    alice: User,
    bob: User,
) -> None:
    alice_headers = make_session_headers(test_settings, alice)
    bob_headers = make_session_headers(test_settings, bob)

    dash = Dashboard(user_id=alice.id, title="Daily", prompt="Summarize")
    db_session.add(dash)
    await db_session.flush()

    now = datetime.now(UTC)
    snap = DashboardSnapshot(
        dashboard_id=dash.id,
        period_start=now - timedelta(days=1),
        period_end=now,
        status="failed",
        content_json={"error": "Timeout"},
    )
    db_session.add(snap)
    await db_session.commit()
    await db_session.refresh(snap)

    snap_id = snap.id

    # Bob cannot delete Alice's snapshot
    assert (
        await client.delete(f"/api/v1/snapshots/{snap_id}", headers=bob_headers)
    ).status_code == 404

    # Alice deletes her snapshot cleanly
    del_resp = await client.delete(f"/api/v1/snapshots/{snap_id}", headers=alice_headers)
    assert del_resp.status_code == 204
    db_session.expire_all()
    assert await db_session.get(DashboardSnapshot, snap_id) is None
    get_deleted = await client.get(f"/api/v1/snapshots/{snap_id}", headers=alice_headers)
    assert get_deleted.status_code == 404


def test_export_openapi_script_writes_valid_openapi_31(tmp_path: Path) -> None:
    out_file = tmp_path / "openapi.json"
    schema = export_openapi(out_file)
    assert out_file.is_file()
    loaded = json.loads(out_file.read_text(encoding="utf-8"))
    assert loaded["openapi"].startswith("3.1")
    assert loaded["info"]["version"] == "0.3.0-alpha"
    assert "/api/v1/ai-configs/{config_id}/test" in loaded["paths"]
    assert "/api/v1/snapshots/{snapshot_id}" in loaded["paths"]
    assert schema["openapi"] == loaded["openapi"]

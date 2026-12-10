"""Tests for standalone zero-secret MCP server, Web-only app, and API/MCP isolation."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import make_session_headers
from ulakrss.api.v1.dashboards import get_adhoc_llm_client
from ulakrss.api.v1.subscriptions import get_url_validator
from ulakrss.config import Settings, get_settings
from ulakrss.db.models import Dashboard, DashboardSnapshot, Entry, User
from ulakrss.db.session import DatabaseManager, get_db_session
from ulakrss.main import create_app
from ulakrss.mcp.app import create_mcp_app
from ulakrss.schemas.ai import DashboardDigest, DigestCitation, DigestSection
from ulakrss.services.ai.llm import ResolvedLLMConfig
from ulakrss.web_app import create_web_app


class FakeMCPLLMClient:
    def __init__(self, entry_id: UUID) -> None:
        self._entry_id = entry_id

    async def generate_digest(
        self,
        config: ResolvedLLMConfig,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[DashboardDigest, dict[str, int]]:
        del config, system_prompt
        assert "<untrusted_article" in user_prompt
        return (
            DashboardDigest(
                headline="On-Demand MCP Topic Summary",
                sections=[
                    DigestSection(
                        heading="Highlights",
                        summary="Summary generated via trigger_digest MCP tool.",
                        citation_entry_ids=[self._entry_id],
                    )
                ],
                key_takeaways=["Key finding from subscribed feeds."],
                citations=[
                    DigestCitation(
                        entry_id=self._entry_id,
                        title="Space Telescope Discovery",
                        url="https://science.example.com/1",
                    )
                ],
            ),
            {"prompt_tokens": 50, "completion_tokens": 40, "total_tokens": 90},
        )

    async def stream_chat(
        self,
        config: ResolvedLLMConfig,
        *,
        messages: list[dict[str, str]],
    ) -> AsyncIterator[str]:
        del config, messages
        yield ""


MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


async def _mcp_rpc(
    client: httpx.AsyncClient,
    *,
    method: str,
    params: dict[str, object] | None = None,
    req_id: int = 1,
    bearer_token: str | None = None,
) -> httpx.Response:
    headers = dict(MCP_HEADERS)
    if bearer_token:
        headers["Authorization"] = f"Bearer {bearer_token}"
    payload: dict[str, object] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return await client.post("/mcp/", json=payload, headers=headers)


async def test_standalone_zero_secret_mcp_auth_scopes_and_all_four_tools(
    test_settings: Settings,
    db_manager: DatabaseManager,
    db_session: AsyncSession,
    alice: User,
    bob: User,
) -> None:
    # Build API server (must NOT expose /mcp anymore)
    api_app = create_app(
        test_settings,
        session_factory_getter=lambda: db_manager.session_factory,
    )

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with db_manager.session_factory() as s:
            yield s

    async def _public_validator(_url: str) -> list[str]:
        return ["93.184.216.34"]

    api_app.dependency_overrides[get_settings] = lambda: test_settings
    api_app.dependency_overrides[get_db_session] = _override_session
    api_app.dependency_overrides[get_url_validator] = lambda: _public_validator

    alice_headers = make_session_headers(test_settings, alice)
    bob_headers = make_session_headers(test_settings, bob)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api_app),
        base_url="http://internal-api",
    ) as setup_client:
        # Confirm /mcp is no longer mounted on the main API process
        no_mcp_on_api = await setup_client.post(
            "/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )
        assert no_mcp_on_api.status_code in {404, 405}

        # Alice creates a PAT WITH mcp scope and a PAT WITHOUT mcp scope
        mcp_pat_resp = await setup_client.post(
            "/api/v1/auth/tokens",
            json={"name": "Claude Desktop", "scopes": ["mcp"]},
            headers=alice_headers,
        )
        assert mcp_pat_resp.status_code == 201
        alice_mcp_pat = mcp_pat_resp.json()["token"]

        no_mcp_pat_resp = await setup_client.post(
            "/api/v1/auth/tokens",
            json={"name": "Read Only", "scopes": ["feeds:read"]},
            headers=alice_headers,
        )
        assert no_mcp_pat_resp.status_code == 201
        alice_no_mcp_pat = no_mcp_pat_resp.json()["token"]

        # Alice configures BYOK AI provider
        ai_resp = await setup_client.post(
            "/api/v1/ai-configs",
            json={"provider": "openai", "model_name": "gpt-4o-mini", "api_key": "sk-mcp-test"},
            headers=alice_headers,
        )
        assert ai_resp.status_code == 201

        # Alice subscribes to Science feed, Bob subscribes to Private feed
        sub_a = await setup_client.post(
            "/api/v1/subscriptions",
            json={
                "url": "https://science.example.com/rss.xml",
                "custom_title": "Science Daily",
                "category": "Science",
            },
            headers=alice_headers,
        )
        sub_b = await setup_client.post(
            "/api/v1/subscriptions",
            json={"url": "https://private.example.com/rss.xml", "category": "Private"},
            headers=bob_headers,
        )
        feed_a_id = UUID(sub_a.json()["feed_id"])
        feed_b_id = UUID(sub_b.json()["feed_id"])

    # Insert entries + completed dashboard snapshots for Alice and Bob
    now = datetime.now(UTC)
    alice_entry = Entry(
        feed_id=feed_a_id,
        guid="sci-1",
        title="Space Telescope Discovery",
        url="https://science.example.com/1",
        content_html="<p>New exoplanet atmosphere detected.</p>",
        content_text="New exoplanet atmosphere detected by telescope.",
        tags=["astronomy", "exoplanet"],
        published_at=now - timedelta(hours=2),
    )
    bob_entry = Entry(
        feed_id=feed_b_id,
        guid="priv-1",
        title="Bob Secret Exoplanet Memo",
        url="https://private.example.com/1",
        content_html="<p>Confidential</p>",
        content_text="Confidential exoplanet memo for Bob only.",
        published_at=now - timedelta(hours=1),
    )
    db_session.add_all([alice_entry, bob_entry])

    alice_dash = Dashboard(
        user_id=alice.id,
        title="Science Briefing",
        prompt="Summarize science discoveries.",
    )
    bob_dash = Dashboard(
        user_id=bob.id,
        title="Bob Secret Dashboard",
        prompt="Secret.",
    )
    db_session.add_all([alice_dash, bob_dash])
    await db_session.flush()

    alice_snap = DashboardSnapshot(
        dashboard_id=alice_dash.id,
        period_start=now - timedelta(days=7),
        period_end=now,
        trigger_type="on_demand",
        status="completed",
        content_json={
            "headline": "Science Weekly",
            "sections": [],
            "key_takeaways": [],
            "citations": [],
        },
        model_used="openai/gpt-4o-mini",
    )
    db_session.add(alice_snap)
    await db_session.commit()
    await db_session.refresh(alice_entry)

    # Wire FakeMCPLLMClient onto the internal API app; standalone MCP app holds ZERO secrets/DB
    api_app.dependency_overrides[get_adhoc_llm_client] = lambda: FakeMCPLLMClient(alice_entry.id)
    mcp_app = create_mcp_app(
        api_base_url="http://internal-api",
        transport=httpx.ASGITransport(app=api_app),
    )

    async with mcp_app.state.mcp_server.session_manager.run(), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mcp_app),
        base_url="http://mcpserver",
    ) as mcp_client:
        # 0. Standalone MCP health probe works without auth
        health = await mcp_client.get("/health")
        assert health.status_code == 200
        assert health.json()["service"] == "ulakrss-mcp"

        # 1. Missing token -> 401
        unauth = await _mcp_rpc(mcp_client, method="tools/list")
        assert unauth.status_code == 401

        # 2. PAT missing "mcp" scope -> 403 (enforced via internal /api/v1/auth/mcp-check)
        forbidden = await _mcp_rpc(
            mcp_client, method="tools/list", bearer_token=alice_no_mcp_pat
        )
        assert forbidden.status_code == 403

        # 3. tools/list returns all 4 tools
        list_resp = await _mcp_rpc(
            mcp_client, method="tools/list", bearer_token=alice_mcp_pat
        )
        assert list_resp.status_code == 200
        tool_names = {t["name"] for t in list_resp.json()["result"]["tools"]}
        assert tool_names == {
            "list_subscriptions",
            "search_entries",
            "get_dashboard_digest",
            "trigger_digest",
        }

        # 4. Tool: list_subscriptions (scoped to Alice only, fetched over internal API)
        subs_resp = await _mcp_rpc(
            mcp_client,
            method="tools/call",
            params={"name": "list_subscriptions", "arguments": {}},
            req_id=2,
            bearer_token=alice_mcp_pat,
        )
        assert subs_resp.status_code == 200
        subs_payload = subs_resp.json()
        assert not subs_payload["result"].get("isError"), subs_payload
        subs_data = json.loads(subs_payload["result"]["content"][0]["text"])["subscriptions"]
        assert len(subs_data) == 1
        assert subs_data[0]["title"] == "Science Daily"

        # 5. Tool: search_entries (FTS5 scoped to Alice only, includes tags)
        search_resp = await _mcp_rpc(
            mcp_client,
            method="tools/call",
            params={"name": "search_entries", "arguments": {"query": "exoplanet"}},
            req_id=3,
            bearer_token=alice_mcp_pat,
        )
        assert search_resp.status_code == 200
        search_data = json.loads(search_resp.json()["result"]["content"][0]["text"])["entries"]
        assert len(search_data) == 1
        assert search_data[0]["entry_id"] == str(alice_entry.id)
        assert search_data[0]["tags"] == ["astronomy", "exoplanet"]

        # 6. Tool: get_dashboard_digest (works for Alice's dashboard, rejects Bob's)
        dash_resp = await _mcp_rpc(
            mcp_client,
            method="tools/call",
            params={
                "name": "get_dashboard_digest",
                "arguments": {"dashboard_id": str(alice_dash.id)},
            },
            req_id=4,
            bearer_token=alice_mcp_pat,
        )
        assert dash_resp.status_code == 200
        dash_data = json.loads(dash_resp.json()["result"]["content"][0]["text"])
        assert dash_data["digest"]["headline"] == "Science Weekly"

        bob_dash_resp = await _mcp_rpc(
            mcp_client,
            method="tools/call",
            params={
                "name": "get_dashboard_digest",
                "arguments": {"dashboard_id": str(bob_dash.id)},
            },
            req_id=5,
            bearer_token=alice_mcp_pat,
        )
        assert bob_dash_resp.status_code == 200
        assert "error" in json.loads(bob_dash_resp.json()["result"]["content"][0]["text"])

        # 7. Tool: trigger_digest (calls internal POST /api/v1/dashboards/adhoc-digest)
        trig_resp = await _mcp_rpc(
            mcp_client,
            method="tools/call",
            params={
                "name": "trigger_digest",
                "arguments": {"topic": "exoplanet", "timeframe_days": 7},
            },
            req_id=6,
            bearer_token=alice_mcp_pat,
        )
        assert trig_resp.status_code == 200
        trig_data = json.loads(trig_resp.json()["result"]["content"][0]["text"])
        assert trig_data["digest"]["headline"] == "On-Demand MCP Topic Summary"
        assert trig_data["source_count"] == 1
        assert trig_data["digest"]["citations"][0]["entry_id"] == str(alice_entry.id)


async def test_web_only_app_and_api_docs_split_isolation(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<html><body>UlakRSS Web</body></html>", encoding="utf-8")
    web_app = create_web_app(
        api_public_url="https://api.rss.example.com/",
        enable_hsts=True,
        web_dist_dir=tmp_path,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=web_app),
        base_url="http://web-ui",
    ) as web_client:
        health = await web_client.get("/healthz")
        assert health.status_code == 200
        assert health.json()["service"] == "ulakrss-web"

        cfg_js = await web_client.get("/config.js")
        assert cfg_js.status_code == 200
        assert '"apiBaseUrl": "https://api.rss.example.com"' in cfg_js.text

        root = await web_client.get("/")
        assert root.status_code == 200
        assert "UlakRSS Web" in root.text

        # Confirm zero API, OpenAPI, or MCP endpoints exist on the Web UI pod
        assert (await web_client.get("/api/v1/health")).status_code == 404
        assert (await web_client.get("/docs")).status_code == 404
        assert (await web_client.get("/openapi.json")).status_code == 404
        assert (await web_client.post("/mcp/", json={})).status_code in {404, 405}

    # Confirm API app respects enable_api_docs=False and split-host OIDC / CORS derivation
    split_settings = Settings(
        _env_file=None,
        app_base_url="https://rss.example.com",
        api_public_url="https://api.rss.example.com",
        oidc_redirect_uri=None,
        session_cookie_domain=".rss.example.com",
        enable_api_docs=False,
        serve_web_ui=False,
    )
    assert (
        split_settings.effective_oidc_redirect_uri
        == "https://api.rss.example.com/api/v1/auth/oidc/callback"
    )
    assert "https://rss.example.com" in split_settings.allowed_cors_origins

    locked_api = create_app(split_settings)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=locked_api),
        base_url="http://api-only",
    ) as api_client:
        assert (await api_client.get("/api/v1/health/live")).status_code == 200
        assert (await api_client.get("/docs")).status_code == 404
        assert (await api_client.get("/openapi.json")).status_code == 404
        assert (await api_client.get("/")).status_code == 404

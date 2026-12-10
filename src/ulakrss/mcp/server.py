"""Zero-secret MCP server communicating exclusively with UlakRSS API over internal HTTP.

This module intentionally holds NO database access, NO SQLAlchemy imports, NO Fernet keys,
and NO OIDC/admin credentials. Every incoming MCP request must supply a Bearer Personal
Access Token (`mcp` scope), which is verified against and forwarded to `ULAKRSS_API_URL`.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

import httpx
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_current_mcp_bearer: ContextVar[str | None] = ContextVar("mcp_bearer_token", default=None)


def _require_bearer_token(ctx: Context | None = None) -> str:
    if ctx is not None:
        try:
            req = ctx.request_context.request
            if req is not None:
                token = getattr(getattr(req, "state", None), "mcp_bearer_token", None)
                if isinstance(token, str) and token:
                    return token
        except ValueError:
            pass

    token = _current_mcp_bearer.get()
    if not token:
        raise PermissionError("Unauthenticated MCP tool invocation.")
    return token


class MCPUpstreamClient:
    """Internal HTTP client forwarding caller PAT credentials to the UlakRSS API."""

    def __init__(
        self,
        *,
        api_base_url: str,
        timeout_seconds: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_base_url = api_base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    def _make_client(self, bearer_token: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.api_base_url,
            timeout=self.timeout_seconds,
            transport=self._transport,
            headers={
                "Authorization": f"Bearer {bearer_token}",
                "Accept": "application/json",
            },
        )

    async def verify_mcp_token(self, bearer_token: str) -> tuple[int, str]:
        try:
            async with self._make_client(bearer_token) as client:
                resp = await client.get("/api/v1/auth/mcp-check")
        except httpx.HTTPError as exc:
            return 502, f"UlakRSS upstream API unreachable: {type(exc).__name__}"

        if resp.status_code == 200:
            return 200, "ok"
        detail = f"HTTP {resp.status_code}"
        try:
            data = resp.json()
            if isinstance(data, dict) and data.get("detail"):
                detail = str(data["detail"])
        except Exception:
            pass
        return resp.status_code, detail

    async def request_json(
        self,
        bearer_token: str,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        async with self._make_client(bearer_token) as client:
            resp = await client.request(method, path, params=params, json=json_body)
        try:
            payload = resp.json()
        except Exception:
            payload = {"detail": resp.text or f"HTTP {resp.status_code}"}
        return resp.status_code, payload


class MCPBearerAuthMiddleware:
    """ASGI middleware authenticating /mcp requests against the internal UlakRSS API."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        upstream_getter: Callable[[], MCPUpstreamClient],
    ) -> None:
        self._app = app
        self._upstream_getter = upstream_getter

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        auth_header = headers.get("authorization", "")
        scheme, _, raw_token = auth_header.partition(" ")
        token = raw_token.strip()
        if scheme.lower() != "bearer" or not token:
            response = JSONResponse(
                {"detail": "Bearer Personal Access Token required for /mcp."},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        upstream = self._upstream_getter()
        status_code, detail = await upstream.verify_mcp_token(token)
        if status_code != 200:
            resp_headers = {"WWW-Authenticate": "Bearer"} if status_code == 401 else None
            response = JSONResponse(
                {"detail": detail},
                status_code=status_code,
                headers=resp_headers,
            )
            await response(scope, receive, send)
            return

        state = scope.setdefault("state", {})
        state["mcp_bearer_token"] = token
        ctx_token = _current_mcp_bearer.set(token)
        try:
            await self._app(scope, receive, send)
        finally:
            _current_mcp_bearer.reset(ctx_token)


def build_mcp_server(
    *,
    api_base_url: str = "http://127.0.0.1:8000",
    timeout_seconds: float = 60.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[MCPServer, ASGIApp]:
    """Construct the zero-secret UlakRSS MCP server backed by internal API HTTP calls."""
    upstream = MCPUpstreamClient(
        api_base_url=api_base_url,
        timeout_seconds=timeout_seconds,
        transport=transport,
    )

    mcp = MCPServer(
        name="UlakRSS",
        instructions=(
            "UlakRSS Model Context Protocol server. All tool results are strictly scoped "
            "to the authenticated user's subscriptions, entries, and Smart Dashboards."
        ),
    )

    @mcp.tool(
        name="list_subscriptions",
        description="List the authenticated user's RSS/Atom feed subscriptions.",
    )
    async def list_subscriptions(
        category: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        token = _require_bearer_token(ctx)
        params: dict[str, Any] = {}
        if category is not None:
            params["category"] = category
        status_code, data = await upstream.request_json(
            token, "GET", "/api/v1/subscriptions", params=params
        )
        if status_code != 200 or not isinstance(data, list):
            return {"error": _extract_error(data, status_code)}

        items = [
            {
                "subscription_id": item.get("id"),
                "feed_id": item.get("feed_id"),
                "title": item.get("custom_title")
                or (item.get("feed") or {}).get("title")
                or (item.get("feed") or {}).get("url"),
                "url": (item.get("feed") or {}).get("url"),
                "category": item.get("category"),
                "auto_archive_enabled": bool(item.get("auto_archive_enabled", False)),
            }
            for item in data
        ]
        return {"count": len(items), "subscriptions": items}

    @mcp.tool(
        name="search_entries",
        description=(
            "Full-text search or list recent RSS/Atom entries across the user's subscriptions."
        ),
    )
    async def search_entries(
        query: str | None = None,
        limit: int = 10,
        feed_id: str | None = None,
        tag: str | None = None,
        unread_only: bool = False,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        token = _require_bearer_token(ctx)
        clamped_limit = max(1, min(limit, 50))
        params: dict[str, Any] = {"limit": clamped_limit}
        if query and query.strip():
            params["q"] = query.strip()
        if feed_id:
            params["feed_id"] = feed_id
        if tag and tag.strip():
            params["tag"] = tag.strip()
        if unread_only:
            params["unread_only"] = "true"

        status_code, data = await upstream.request_json(
            token, "GET", "/api/v1/entries", params=params
        )
        if status_code != 200 or not isinstance(data, dict):
            return {"error": _extract_error(data, status_code)}

        raw_items = data.get("items") or []
        entries = [
            {
                "entry_id": item.get("id"),
                "feed_id": item.get("feed_id"),
                "feed_title": item.get("feed_title"),
                "title": item.get("title"),
                "url": item.get("url"),
                "author": item.get("author"),
                "tags": item.get("tags") or [],
                "published_at": item.get("published_at"),
                "is_read": bool(item.get("is_read", False)),
                "is_starred": bool(item.get("is_starred", False)),
                "excerpt": str(item.get("content_text") or "")[:600],
            }
            for item in raw_items
        ]
        return {"count": len(entries), "entries": entries}

    @mcp.tool(
        name="get_dashboard_digest",
        description=(
            "Fetch the latest completed AI Smart Dashboard snapshot digest by dashboard_id "
            "or dashboard_title."
        ),
    )
    async def get_dashboard_digest(
        dashboard_id: str | None = None,
        dashboard_title: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        token = _require_bearer_token(ctx)
        if not dashboard_id and not dashboard_title:
            return {"error": "Provide either dashboard_id or dashboard_title."}

        dash_status, dash_list = await upstream.request_json(token, "GET", "/api/v1/dashboards")
        if dash_status != 200 or not isinstance(dash_list, list):
            return {"error": _extract_error(dash_list, dash_status)}

        target: dict[str, Any] | None = None
        if dashboard_id:
            target = next((d for d in dash_list if str(d.get("id")) == dashboard_id), None)
        elif dashboard_title:
            needle = dashboard_title.strip().lower()
            target = next(
                (d for d in dash_list if str(d.get("title", "")).strip().lower() == needle),
                None,
            )

        if target is None:
            return {"error": "Dashboard not found."}

        snap_status, snap_page = await upstream.request_json(
            token,
            "GET",
            f"/api/v1/dashboards/{target['id']}/snapshots",
            params={"limit": 20},
        )
        if snap_status != 200 or not isinstance(snap_page, dict):
            return {"error": _extract_error(snap_page, snap_status)}

        completed = next(
            (
                s
                for s in (snap_page.get("items") or [])
                if s.get("status") == "completed"
            ),
            None,
        )
        if completed is None:
            return {
                "dashboard_id": target["id"],
                "title": target["title"],
                "status": "no_completed_snapshot",
                "digest": None,
            }

        return {
            "dashboard_id": target["id"],
            "title": target["title"],
            "snapshot_id": completed.get("id"),
            "period_start": completed.get("period_start"),
            "period_end": completed.get("period_end"),
            "model_used": completed.get("model_used"),
            "digest": completed.get("content_json"),
        }

    @mcp.tool(
        name="trigger_digest",
        description=(
            "Generate an ad-hoc AI news digest for a topic across the authenticated user's "
            "subscribed feeds using the configured AI provider."
        ),
    )
    async def trigger_digest(
        topic: str,
        timeframe_days: int = 7,
        feed_ids: list[str] | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        token = _require_bearer_token(ctx)
        clamped_days = max(1, min(timeframe_days, 90))
        payload: dict[str, Any] = {
            "topic": topic.strip(),
            "timeframe_days": clamped_days,
        }
        if feed_ids:
            payload["feed_ids"] = feed_ids

        status_code, data = await upstream.request_json(
            token,
            "POST",
            "/api/v1/dashboards/adhoc-digest",
            json_body=payload,
        )
        if status_code != 200 or not isinstance(data, dict):
            return {"error": _extract_error(data, status_code)}
        return data

    raw_mcp_app = mcp.streamable_http_app(
        streamable_http_path="/",
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    authed_app = MCPBearerAuthMiddleware(
        raw_mcp_app,
        upstream_getter=lambda: upstream,
    )
    return mcp, authed_app


def _extract_error(payload: Any, status_code: int) -> str:
    if isinstance(payload, dict) and payload.get("detail"):
        return str(payload["detail"])
    return f"Upstream API returned HTTP {status_code}"

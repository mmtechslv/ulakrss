"""Native MCP server mounted at /mcp with PAT authentication and core UlakRSS tools."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from datetime import timedelta
from typing import Any
from uuid import UUID

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from ulakrss import __version__
from ulakrss.config import Settings, get_settings
from ulakrss.core.security import hash_pat
from ulakrss.db.models import (
    Dashboard,
    DashboardSnapshot,
    Entry,
    Feed,
    Subscription,
    User,
    UserAPIToken,
    utcnow,
)
from ulakrss.db.session import get_db_manager
from ulakrss.repositories.search import get_search_repository
from ulakrss.services.ai.chat import retrieve_chat_context_entries
from ulakrss.services.ai.dashboards import (
    AIConfigMissingError,
    _sanitize_digest_citations,
    resolve_user_ai_config,
)
from ulakrss.services.ai.llm import LiteLLMClient, LLMClient, LLMServiceError
from ulakrss.services.ai.prompts import DASHBOARD_SYSTEM_PROMPT, build_dashboard_user_prompt

_current_mcp_user_id: ContextVar[UUID | None] = ContextVar("mcp_user_id", default=None)


def _require_mcp_user_id(ctx: Context | None = None) -> UUID:
    if ctx is not None:
        try:
            req = ctx.request_context.request
            if req is not None:
                state_uid = getattr(getattr(req, "state", None), "mcp_user_id", None)
                if isinstance(state_uid, UUID):
                    return state_uid
        except ValueError:
            pass

    user_id = _current_mcp_user_id.get()
    if user_id is None:
        raise PermissionError("Unauthenticated MCP tool invocation.")
    return user_id


class MCPPATAuthMiddleware:
    """ASGI middleware authenticating /mcp requests with Personal Access Tokens (`mcp` scope)."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        session_factory_getter: Callable[[], async_sessionmaker[AsyncSession]],
        required_scope: str = "mcp",
    ) -> None:
        self._app = app
        self._session_factory_getter = session_factory_getter
        self._required_scope = required_scope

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
        if scheme.lower() != "bearer" or not raw_token.strip():
            response = JSONResponse(
                {"detail": "Bearer Personal Access Token required for /mcp."},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        token_hash = hash_pat(raw_token.strip())
        session_factory = self._session_factory_getter()
        async with session_factory() as session:
            stmt = select(UserAPIToken).where(UserAPIToken.token_hash == token_hash)
            pat = (await session.execute(stmt)).scalar_one_or_none()
            if pat is None:
                response = JSONResponse(
                    {"detail": "Invalid API token."},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return

            now = utcnow()
            if pat.expires_at is not None and pat.expires_at <= now:
                response = JSONResponse(
                    {"detail": "API token has expired."},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return

            scopes = set(pat.scopes or [])
            if "*" not in scopes and self._required_scope not in scopes:
                response = JSONResponse(
                    {"detail": f"Token is missing required scope: {self._required_scope!r}."},
                    status_code=403,
                )
                await response(scope, receive, send)
                return

            user = await session.get(User, pat.user_id)
            if user is None:
                response = JSONResponse({"detail": "Token user not found."}, status_code=401)
                await response(scope, receive, send)
                return

            pat.last_used_at = now
            await session.commit()
            user_id = user.id

        scope.setdefault("state", {})["mcp_user_id"] = user_id
        ctx_token = _current_mcp_user_id.set(user_id)
        try:
            await self._app(scope, receive, send)
        finally:
            _current_mcp_user_id.reset(ctx_token)


def build_mcp_server(
    *,
    settings_getter: Callable[[], Settings] = get_settings,
    session_factory_getter: Callable[[], async_sessionmaker[AsyncSession]] | None = None,
    llm_client_getter: Callable[[], LLMClient] | None = None,
) -> tuple[MCPServer, ASGIApp]:
    """Create the UlakRSS MCPServer and its PAT-authenticated Streamable HTTP ASGI app."""
    get_factory = session_factory_getter or (lambda: get_db_manager().session_factory)
    get_llm = llm_client_getter or (lambda: LiteLLMClient(settings=settings_getter()))

    mcp = MCPServer(
        name="UlakRSS",
        version=__version__,
        instructions=(
            "Access the authenticated user's RSS subscriptions, full-text article search, "
            "AI Smart Dashboard digests, and on-demand topic summaries."
        ),
    )

    @mcp.tool(
        name="list_subscriptions",
        description="Return the authenticated user's subscribed RSS/Atom feeds and categories.",
    )
    async def list_subscriptions(
        ctx: Context,
        category: str | None = None,
    ) -> dict[str, Any]:
        user_id = _require_mcp_user_id(ctx)
        session_factory = get_factory()
        async with session_factory() as session:
            stmt = (
                select(Subscription)
                .options(selectinload(Subscription.feed))
                .where(Subscription.user_id == user_id)
                .order_by(Subscription.category.asc(), Subscription.created_at.desc())
            )
            if category is not None:
                stmt = stmt.where(Subscription.category == category)

            subs = (await session.execute(stmt)).scalars().all()
            return {
                "subscriptions": [
                    {
                        "subscription_id": str(sub.id),
                        "feed_id": str(sub.feed_id),
                        "url": sub.feed.url,
                        "title": sub.custom_title or sub.feed.title,
                        "category": sub.category,
                        "auto_archive_enabled": sub.auto_archive_enabled,
                    }
                    for sub in subs
                ]
            }

    @mcp.tool(
        name="search_entries",
        description=(
            "Full-text search across the authenticated user's subscribed RSS entries "
            "with optional feed_id and since_days filters."
        ),
    )
    async def search_entries(
        ctx: Context,
        query: str,
        feed_id: str | None = None,
        since_days: int | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        user_id = _require_mcp_user_id(ctx)
        clamped_limit = max(1, min(limit, 50))
        parsed_feed_id = UUID(feed_id) if feed_id else None

        session_factory = get_factory()
        async with session_factory() as session:
            search_repo = get_search_repository(session)
            matched_ids = await search_repo.search_entry_ids(
                session,
                user_id=user_id,
                query=query,
                feed_id=parsed_feed_id,
                limit=clamped_limit,
            )
            if not matched_ids:
                return {"entries": []}

            stmt = (
                select(Entry, Feed, Subscription)
                .join(Feed, Feed.id == Entry.feed_id)
                .join(
                    Subscription,
                    and_(
                        Subscription.feed_id == Entry.feed_id,
                        Subscription.user_id == user_id,
                    ),
                )
                .where(Entry.id.in_(matched_ids))
            )
            if since_days is not None and since_days > 0:
                cutoff = utcnow() - timedelta(days=since_days)
                stmt = stmt.where(Entry.published_at >= cutoff)

            rows = (await session.execute(stmt)).all()
            by_id = {entry.id: (entry, feed, sub) for entry, feed, sub in rows}

            results: list[dict[str, Any]] = []
            for eid in matched_ids:
                if eid not in by_id:
                    continue
                entry, feed, sub = by_id[eid]
                results.append(
                    {
                        "entry_id": str(entry.id),
                        "feed_id": str(entry.feed_id),
                        "feed_title": sub.custom_title or feed.title,
                        "title": entry.title,
                        "url": entry.url,
                        "author": entry.author,
                        "published_at": entry.published_at.isoformat(),
                        "snippet": (entry.content_text or "")[:600],
                    }
                )
            return {"entries": results}

    @mcp.tool(
        name="get_dashboard_digest",
        description=(
            "Fetch the latest (or a specific historical snapshot_id) AI digest snapshot "
            "for a Smart Dashboard owned by the authenticated user."
        ),
    )
    async def get_dashboard_digest(
        ctx: Context,
        dashboard_id: str,
        snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        user_id = _require_mcp_user_id(ctx)
        parsed_dash_id = UUID(dashboard_id)
        parsed_snap_id = UUID(snapshot_id) if snapshot_id else None

        session_factory = get_factory()
        async with session_factory() as session:
            dash_stmt = select(Dashboard).where(
                Dashboard.id == parsed_dash_id,
                Dashboard.user_id == user_id,
            )
            dashboard = (await session.execute(dash_stmt)).scalar_one_or_none()
            if dashboard is None:
                return {"error": "Dashboard not found."}

            snap_stmt = select(DashboardSnapshot).where(
                DashboardSnapshot.dashboard_id == dashboard.id
            )
            if parsed_snap_id is not None:
                snap_stmt = snap_stmt.where(DashboardSnapshot.id == parsed_snap_id)
            else:
                snap_stmt = snap_stmt.where(DashboardSnapshot.status == "completed").order_by(
                    DashboardSnapshot.created_at.desc()
                )

            snapshot = (await session.execute(snap_stmt.limit(1))).scalar_one_or_none()
            if snapshot is None:
                return {
                    "dashboard_id": str(dashboard.id),
                    "dashboard_title": dashboard.title,
                    "status": "no_snapshot",
                    "digest": None,
                }

            return {
                "dashboard_id": str(dashboard.id),
                "dashboard_title": dashboard.title,
                "snapshot_id": str(snapshot.id),
                "status": snapshot.status,
                "trigger_type": snapshot.trigger_type,
                "period_start": snapshot.period_start.isoformat(),
                "period_end": snapshot.period_end.isoformat(),
                "model_used": snapshot.model_used,
                "digest": snapshot.content_json,
                "created_at": snapshot.created_at.isoformat(),
            }

    @mcp.tool(
        name="trigger_digest",
        description=(
            "Generate an on-demand AI summary digest for a custom topic and timeframe "
            "across the authenticated user's subscribed feeds."
        ),
    )
    async def trigger_digest(
        ctx: Context,
        topic: str,
        timeframe_days: int = 7,
        feed_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        user_id = _require_mcp_user_id(ctx)
        clamped_days = max(1, min(timeframe_days, 90))
        parsed_feeds = [UUID(fid) for fid in feed_ids] if feed_ids else None
        cfg = settings_getter()

        session_factory = get_factory()
        async with session_factory() as session:
            entries = await retrieve_chat_context_entries(
                session,
                user_id=user_id,
                query=topic,
                feed_ids=parsed_feeds,
                timeframe_days=clamped_days,
                limit=25,
            )
            if not entries:
                return {
                    "topic": topic,
                    "timeframe_days": clamped_days,
                    "model_used": "none",
                    "source_count": 0,
                    "digest": {
                        "headline": f"No recent subscribed articles found for '{topic}'",
                        "sections": [],
                        "key_takeaways": [],
                        "citations": [],
                    },
                }

            try:
                resolved_ai = await resolve_user_ai_config(
                    session,
                    user_id=user_id,
                    settings=cfg,
                )
            except AIConfigMissingError as exc:
                return {"error": str(exc)}

            user_prompt = build_dashboard_user_prompt(
                dashboard_title=f"Ad-hoc Digest: {topic}",
                dashboard_prompt=f"Summarize recent news about: {topic}",
                entries=entries,
            )
            try:
                digest, token_usage = await get_llm().generate_digest(
                    resolved_ai,
                    system_prompt=DASHBOARD_SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                )
            except LLMServiceError as exc:
                return {"error": str(exc)}

            sanitized = _sanitize_digest_citations(digest, entries)
            return {
                "topic": topic,
                "timeframe_days": clamped_days,
                "model_used": resolved_ai.litellm_model,
                "token_usage": token_usage,
                "source_count": len(entries),
                "digest": sanitized.model_dump(mode="json"),
            }

    raw_mcp_app = mcp.streamable_http_app(
        streamable_http_path="/",
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    authed_app = MCPPATAuthMiddleware(
        raw_mcp_app,
        session_factory_getter=get_factory,
        required_scope="mcp",
    )
    return mcp, authed_app

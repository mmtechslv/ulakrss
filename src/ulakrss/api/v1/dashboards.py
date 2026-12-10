"""Smart Dashboards CRUD, on-demand refresh (202), snapshot history, and SSE streaming."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.auth.dependencies import AuthContext, require_any_scope, require_scope
from ulakrss.config import Settings, get_settings
from ulakrss.db.models import Dashboard, DashboardSnapshot, utcnow
from ulakrss.db.session import get_db_session
from ulakrss.schemas.ai import (
    AdhocDigestRequest,
    AdhocDigestResponse,
    DashboardCreate,
    DashboardDigest,
    DashboardRead,
    DashboardRefreshResponse,
    DashboardSnapshotRead,
    DashboardUpdate,
)
from ulakrss.schemas.common import CursorPage, decode_entry_cursor, encode_entry_cursor
from ulakrss.services.ai.chat import retrieve_chat_context_entries
from ulakrss.services.ai.dashboards import (
    AIConfigMissingError,
    _sanitize_digest_citations,
    cancel_dashboard_snapshot,
    enqueue_dashboard_snapshot,
    resolve_user_ai_config,
)
from ulakrss.services.ai.llm import LiteLLMClient, LLMClient, LLMServiceError
from ulakrss.services.ai.prompts import DASHBOARD_SYSTEM_PROMPT, build_dashboard_user_prompt

router = APIRouter(tags=["dashboards"])

TERMINAL_SNAPSHOT_STATUSES = frozenset({"completed", "failed", "cancelled"})
SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _format_sse(event: str, data: object) -> str:
    payload = json.dumps(data, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


def get_adhoc_llm_client(settings: Settings = Depends(get_settings)) -> LLMClient:
    """FastAPI dependency returning the LLMClient for ad-hoc digests (overrideable in tests)."""
    return LiteLLMClient(settings=settings)


@router.get("/dashboards", response_model=list[DashboardRead])
async def list_dashboards(
    auth: AuthContext = Depends(require_any_scope("ai:read", "mcp")),
    session: AsyncSession = Depends(get_db_session),
) -> list[DashboardRead]:
    """List all Smart Dashboards owned by the authenticated user."""
    stmt = (
        select(Dashboard)
        .where(Dashboard.user_id == auth.user.id)
        .order_by(Dashboard.created_at.desc())
    )
    dashboards = (await session.execute(stmt)).scalars().all()
    return [DashboardRead.model_validate(d) for d in dashboards]


@router.post("/dashboards", response_model=DashboardRead, status_code=status.HTTP_201_CREATED)
async def create_dashboard(
    body: DashboardCreate,
    auth: AuthContext = Depends(require_scope("ai:write")),
    session: AsyncSession = Depends(get_db_session),
) -> DashboardRead:
    """Create a new AI Smart Dashboard (on-demand by default, opt-in cron schedule)."""
    now = utcnow()
    dashboard = Dashboard(
        user_id=auth.user.id,
        title=body.title.strip(),
        prompt=body.prompt.strip(),
        feed_ids=[str(fid) for fid in body.feed_ids] if body.feed_ids is not None else None,
        timeframe_days=body.timeframe_days,
        auto_schedule_enabled=body.auto_schedule_enabled,
        schedule_cron=body.schedule_cron,
        max_archived_snapshots=body.max_archived_snapshots,
        created_at=now,
        updated_at=now,
    )
    session.add(dashboard)
    await session.commit()
    await session.refresh(dashboard)
    return DashboardRead.model_validate(dashboard)


@router.post("/dashboards/adhoc-digest", response_model=AdhocDigestResponse)
async def create_adhoc_digest(
    body: AdhocDigestRequest,
    auth: AuthContext = Depends(require_any_scope("ai:write", "mcp")),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    llm_client: LLMClient = Depends(get_adhoc_llm_client),
) -> AdhocDigestResponse:
    """Generate an on-demand cited AI topic digest across the user's subscribed entries."""
    topic = body.topic.strip()
    entries = await retrieve_chat_context_entries(
        session,
        user_id=auth.user.id,
        query=topic,
        feed_ids=body.feed_ids,
        timeframe_days=body.timeframe_days,
        limit=25,
    )
    if not entries:
        return AdhocDigestResponse(
            topic=topic,
            timeframe_days=body.timeframe_days,
            model_used="none",
            source_count=0,
            digest=DashboardDigest(
                headline=f"No recent subscribed articles found for '{topic}'",
                sections=[],
                key_takeaways=[],
                citations=[],
            ),
        )

    try:
        resolved_ai = await resolve_user_ai_config(
            session,
            user_id=auth.user.id,
            settings=settings,
        )
    except AIConfigMissingError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    user_prompt = build_dashboard_user_prompt(
        dashboard_title=f"Ad-hoc Digest: {topic}",
        dashboard_prompt=f"Summarize recent news about: {topic}",
        entries=entries,
    )
    try:
        digest, token_usage = await llm_client.generate_digest(
            resolved_ai,
            system_prompt=DASHBOARD_SYSTEM_PROMPT,
            user_prompt=user_prompt,
        )
    except LLMServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    sanitized = _sanitize_digest_citations(digest, entries)
    return AdhocDigestResponse(
        topic=topic,
        timeframe_days=body.timeframe_days,
        model_used=resolved_ai.litellm_model,
        source_count=len(entries),
        digest=sanitized,
        token_usage=token_usage,
    )


@router.get("/dashboards/{dashboard_id}", response_model=DashboardRead)
async def get_dashboard(
    dashboard_id: UUID,
    auth: AuthContext = Depends(require_any_scope("ai:read", "mcp")),
    session: AsyncSession = Depends(get_db_session),
) -> DashboardRead:
    """Fetch a Smart Dashboard owned by the authenticated user."""
    stmt = select(Dashboard).where(
        Dashboard.id == dashboard_id,
        Dashboard.user_id == auth.user.id,
    )
    dashboard = (await session.execute(stmt)).scalar_one_or_none()
    if dashboard is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dashboard not found.")
    return DashboardRead.model_validate(dashboard)


@router.patch("/dashboards/{dashboard_id}", response_model=DashboardRead)
async def update_dashboard(
    dashboard_id: UUID,
    body: DashboardUpdate,
    auth: AuthContext = Depends(require_scope("ai:write")),
    session: AsyncSession = Depends(get_db_session),
) -> DashboardRead:
    """Update a Smart Dashboard owned by the authenticated user."""
    stmt = select(Dashboard).where(
        Dashboard.id == dashboard_id,
        Dashboard.user_id == auth.user.id,
    )
    dashboard = (await session.execute(stmt)).scalar_one_or_none()
    if dashboard is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dashboard not found.")

    updates = body.model_dump(exclude_unset=True)
    if "title" in updates and updates["title"] is not None:
        dashboard.title = str(updates["title"]).strip()
    if "prompt" in updates and updates["prompt"] is not None:
        dashboard.prompt = str(updates["prompt"]).strip()
    if "feed_ids" in updates:
        dashboard.feed_ids = (
            [str(fid) for fid in body.feed_ids] if body.feed_ids is not None else None
        )
    if "timeframe_days" in updates and updates["timeframe_days"] is not None:
        dashboard.timeframe_days = int(updates["timeframe_days"])
    if "auto_schedule_enabled" in updates and updates["auto_schedule_enabled"] is not None:
        dashboard.auto_schedule_enabled = bool(updates["auto_schedule_enabled"])
    if "schedule_cron" in updates:
        dashboard.schedule_cron = updates["schedule_cron"]
    if "max_archived_snapshots" in updates:
        dashboard.max_archived_snapshots = updates["max_archived_snapshots"]

    if dashboard.auto_schedule_enabled and not dashboard.schedule_cron:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="schedule_cron is required when auto_schedule_enabled is true.",
        )

    dashboard.updated_at = utcnow()
    await session.commit()
    await session.refresh(dashboard)
    return DashboardRead.model_validate(dashboard)


@router.delete("/dashboards/{dashboard_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_dashboard(
    dashboard_id: UUID,
    auth: AuthContext = Depends(require_scope("ai:write")),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    """Delete a Smart Dashboard and its historical snapshots."""
    stmt = select(Dashboard).where(
        Dashboard.id == dashboard_id,
        Dashboard.user_id == auth.user.id,
    )
    dashboard = (await session.execute(stmt)).scalar_one_or_none()
    if dashboard is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dashboard not found.")

    await session.delete(dashboard)
    await session.commit()


@router.post(
    "/dashboards/{dashboard_id}/refresh",
    response_model=DashboardRefreshResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def refresh_dashboard(
    dashboard_id: UUID,
    auth: AuthContext = Depends(require_scope("ai:write")),
    session: AsyncSession = Depends(get_db_session),
) -> DashboardRefreshResponse:
    """Queue an on-demand dashboard snapshot for the worker and return 202 Accepted."""
    stmt = select(Dashboard).where(
        Dashboard.id == dashboard_id,
        Dashboard.user_id == auth.user.id,
    )
    dashboard = (await session.execute(stmt)).scalar_one_or_none()
    if dashboard is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dashboard not found.")

    snapshot = await enqueue_dashboard_snapshot(session, dashboard, trigger_type="on_demand")
    return DashboardRefreshResponse(
        snapshot_id=snapshot.id,
        status=snapshot.status,
        stream_url=f"/api/v1/snapshots/{snapshot.id}/stream",
    )


@router.get(
    "/dashboards/{dashboard_id}/snapshots",
    response_model=CursorPage[DashboardSnapshotRead],
)
async def list_dashboard_snapshots(
    dashboard_id: UUID,
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None),
    auth: AuthContext = Depends(require_any_scope("ai:read", "mcp")),
    session: AsyncSession = Depends(get_db_session),
) -> CursorPage[DashboardSnapshotRead]:
    """Cursor-paginated historical snapshot list for a dashboard's archive switcher."""
    owner_check = select(Dashboard.id).where(
        Dashboard.id == dashboard_id,
        Dashboard.user_id == auth.user.id,
    )
    if (await session.execute(owner_check)).scalar_one_or_none() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dashboard not found.")

    stmt = select(DashboardSnapshot).where(DashboardSnapshot.dashboard_id == dashboard_id)
    if cursor:
        try:
            cursor_created_at, cursor_id = decode_entry_cursor(cursor)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        stmt = stmt.where(
            or_(
                DashboardSnapshot.created_at < cursor_created_at,
                and_(
                    DashboardSnapshot.created_at == cursor_created_at,
                    DashboardSnapshot.id < cursor_id,
                ),
            )
        )

    stmt = stmt.order_by(DashboardSnapshot.created_at.desc(), DashboardSnapshot.id.desc()).limit(
        limit + 1
    )
    rows = list((await session.execute(stmt)).scalars().all())
    has_more = len(rows) > limit
    page_rows = rows[:limit]

    next_cursor = None
    if has_more and page_rows:
        last = page_rows[-1]
        next_cursor = encode_entry_cursor(last.created_at, last.id)

    return CursorPage(
        items=[DashboardSnapshotRead.model_validate(snap) for snap in page_rows],
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.get("/snapshots/{snapshot_id}", response_model=DashboardSnapshotRead)
async def get_snapshot(
    snapshot_id: UUID,
    auth: AuthContext = Depends(require_scope("ai:read")),
    session: AsyncSession = Depends(get_db_session),
) -> DashboardSnapshotRead:
    """Fetch a single dashboard snapshot owned by the authenticated user."""
    stmt = (
        select(DashboardSnapshot)
        .join(Dashboard, Dashboard.id == DashboardSnapshot.dashboard_id)
        .where(
            DashboardSnapshot.id == snapshot_id,
            Dashboard.user_id == auth.user.id,
        )
    )
    snapshot = (await session.execute(stmt)).scalar_one_or_none()
    if snapshot is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Snapshot not found.")
    return DashboardSnapshotRead.model_validate(snapshot)


@router.delete("/snapshots/{snapshot_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_snapshot(
    snapshot_id: UUID,
    auth: AuthContext = Depends(require_scope("ai:write")),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    """Delete a dashboard snapshot owned by the authenticated user."""
    stmt = (
        select(DashboardSnapshot)
        .join(Dashboard, Dashboard.id == DashboardSnapshot.dashboard_id)
        .where(
            DashboardSnapshot.id == snapshot_id,
            Dashboard.user_id == auth.user.id,
        )
    )
    snapshot = (await session.execute(stmt)).scalar_one_or_none()
    if snapshot is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Snapshot not found.")

    await session.delete(snapshot)
    await session.commit()


@router.post("/snapshots/{snapshot_id}/cancel", response_model=DashboardSnapshotRead)
async def cancel_snapshot(
    snapshot_id: UUID,
    auth: AuthContext = Depends(require_scope("ai:write")),
    session: AsyncSession = Depends(get_db_session),
) -> DashboardSnapshotRead:
    """Cancel a pending or mid-run dashboard snapshot owned by the authenticated user."""
    snapshot, outcome = await cancel_dashboard_snapshot(
        session,
        snapshot_id=snapshot_id,
        user_id=auth.user.id,
    )
    if snapshot is None or outcome == "not_found":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Snapshot not found.")
    if outcome == "already_terminal":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Snapshot already {snapshot.status}.",
        )
    return DashboardSnapshotRead.model_validate(snapshot)


@router.get("/snapshots/{snapshot_id}/stream")
async def stream_snapshot_progress(
    snapshot_id: UUID,
    request: Request,
    poll_interval_seconds: float = Query(default=0.5, ge=0.05, le=5.0),
    max_wait_seconds: float = Query(default=120.0, ge=0.5, le=300.0),
    auth: AuthContext = Depends(require_scope("ai:read")),
    session: AsyncSession = Depends(get_db_session),
) -> StreamingResponse:
    """Stream snapshot generation progress and final digest via Server-Sent Events (SSE)."""
    stmt = (
        select(DashboardSnapshot)
        .join(Dashboard, Dashboard.id == DashboardSnapshot.dashboard_id)
        .where(
            DashboardSnapshot.id == snapshot_id,
            Dashboard.user_id == auth.user.id,
        )
    )
    initial = (await session.execute(stmt)).scalar_one_or_none()
    if initial is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Snapshot not found.")

    async def _event_generator() -> AsyncIterator[str]:
        elapsed = 0.0
        last_status: str | None = None
        while True:
            if await request.is_disconnected():
                break

            session.expire_all()
            current = (await session.execute(stmt)).scalar_one_or_none()
            if current is None:
                yield _format_sse("error", {"detail": "Snapshot was deleted."})
                break

            if current.status != last_status:
                last_status = current.status
                yield _format_sse(
                    "status",
                    {"snapshot_id": str(current.id), "status": current.status},
                )

            if current.status in TERMINAL_SNAPSHOT_STATUSES:
                payload = DashboardSnapshotRead.model_validate(current).model_dump(mode="json")
                yield _format_sse("snapshot", payload)
                break

            if elapsed >= max_wait_seconds:
                yield _format_sse(
                    "timeout",
                    {"snapshot_id": str(current.id), "status": current.status},
                )
                break

            await asyncio.sleep(poll_interval_seconds)
            elapsed += poll_interval_seconds

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )

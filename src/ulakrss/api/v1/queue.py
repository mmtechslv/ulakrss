"""User-scoped background action queue endpoints (digests & PDF archives)."""

from __future__ import annotations

from typing import Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.auth.dependencies import AuthContext, require_any_scope
from ulakrss.db.models import Dashboard, DashboardSnapshot, Entry, EntryArchive, Subscription
from ulakrss.db.session import get_db_session
from ulakrss.schemas.queue import QueueItemKind, QueueItemRead, QueueItemStatus, QueueListResponse
from ulakrss.services.ai.dashboards import cancel_dashboard_snapshot
from ulakrss.services.archive.service import cancel_entry_archive

router = APIRouter(prefix="/queue", tags=["queue"])

_ACTIVE_STATUSES = frozenset({"pending", "generating"})
_KNOWN_STATUSES = frozenset({"pending", "generating", "completed", "failed", "cancelled"})


def _normalize_status(raw: str) -> QueueItemStatus:
    if raw in _KNOWN_STATUSES:
        return cast(QueueItemStatus, raw)
    return "failed"


def _snapshot_to_queue_item(snap: DashboardSnapshot, dashboard: Dashboard) -> QueueItemRead:
    norm_status = _normalize_status(snap.status)
    err: str | None = None
    if norm_status == "failed" and isinstance(snap.content_json, dict):
        raw_err = snap.content_json.get("error")
        if raw_err:
            err = str(raw_err)
    return QueueItemRead(
        id=snap.id,
        kind="dashboard_digest",
        title=dashboard.title,
        subtitle=f"{snap.trigger_type.replace('_', ' ')} digest ({dashboard.timeframe_days}d)",
        status=norm_status,
        target_id=dashboard.id,
        model_used=snap.model_used,
        error=err,
        created_at=snap.created_at,
        cancellable=norm_status in _ACTIVE_STATUSES,
    )


def _archive_to_queue_item(archive: EntryArchive, entry: Entry) -> QueueItemRead:
    norm_status = _normalize_status(archive.status)
    return QueueItemRead(
        id=archive.id,
        kind="pdf_archive",
        title=entry.title,
        subtitle=f"PDF archive ({archive.storage_backend})",
        status=norm_status,
        target_id=entry.id,
        model_used=None,
        error=None,
        created_at=archive.created_at,
        cancellable=norm_status in _ACTIVE_STATUSES,
    )


@router.get("", response_model=QueueListResponse)
async def list_queue(
    status_filter: Literal["active", "all"] = Query(default="all"),
    limit: int = Query(default=50, ge=1, le=100),
    auth: AuthContext = Depends(require_any_scope("ai:read", "feeds:read", "entries:read")),
    session: AsyncSession = Depends(get_db_session),
) -> QueueListResponse:
    """List user-scoped AI dashboard snapshots and PDF archive jobs."""
    snap_stmt = (
        select(DashboardSnapshot, Dashboard)
        .join(Dashboard, Dashboard.id == DashboardSnapshot.dashboard_id)
        .where(Dashboard.user_id == auth.user.id)
        .order_by(DashboardSnapshot.created_at.desc())
        .limit(limit)
    )
    snap_rows = (await session.execute(snap_stmt)).all()

    arch_stmt = (
        select(EntryArchive, Entry)
        .join(Entry, Entry.id == EntryArchive.entry_id)
        .join(
            Subscription,
            (Subscription.feed_id == Entry.feed_id) & (Subscription.user_id == auth.user.id),
        )
        .order_by(EntryArchive.created_at.desc())
        .limit(limit)
    )
    arch_rows = (await session.execute(arch_stmt)).all()

    all_items: list[QueueItemRead] = [
        _snapshot_to_queue_item(snap, dash) for snap, dash in snap_rows
    ] + [_archive_to_queue_item(arch, entry) for arch, entry in arch_rows]

    active_count = sum(1 for item in all_items if item.status in _ACTIVE_STATUSES)
    if status_filter == "active":
        filtered = [item for item in all_items if item.status in _ACTIVE_STATUSES]
    else:
        filtered = all_items

    # Sort active items first (generating -> pending), then newest first.
    priority = {"generating": 0, "pending": 1}
    filtered.sort(
        key=lambda item: (
            priority.get(item.status, 2),
            -item.created_at.timestamp(),
        )
    )

    return QueueListResponse(
        active_count=active_count,
        items=filtered[:limit],
    )


@router.post("/{kind}/{item_id}/cancel", response_model=QueueItemRead)
async def cancel_queue_item(
    kind: QueueItemKind,
    item_id: UUID,
    auth: AuthContext = Depends(require_any_scope("ai:write", "feeds:write", "entries:write")),
    session: AsyncSession = Depends(get_db_session),
) -> QueueItemRead:
    """Cancel a pending or mid-run queue item owned by the authenticated user."""
    if kind == "dashboard_digest":
        snapshot, outcome = await cancel_dashboard_snapshot(
            session,
            snapshot_id=item_id,
            user_id=auth.user.id,
        )
        if snapshot is None or outcome == "not_found":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Queue item not found."
            )
        if outcome == "already_terminal":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Queue item already {snapshot.status}.",
            )
        dashboard = await session.get(Dashboard, snapshot.dashboard_id)
        assert dashboard is not None
        return _snapshot_to_queue_item(snapshot, dashboard)

    archive, outcome = await cancel_entry_archive(
        session,
        archive_id=item_id,
        user_id=auth.user.id,
    )
    if archive is None or outcome == "not_found":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Queue item not found.")
    if outcome == "already_terminal":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Queue item already {archive.status}.",
        )
    entry = await session.get(Entry, archive.entry_id)
    assert entry is not None
    return _archive_to_queue_item(archive, entry)

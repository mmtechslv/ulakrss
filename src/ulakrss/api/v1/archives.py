"""On-demand PDF archive trigger, status lookup, and authenticated PDF download endpoints."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.auth.dependencies import AuthContext, require_scope
from ulakrss.config import Settings, get_settings
from ulakrss.db.models import Entry, EntryArchive, Subscription
from ulakrss.db.session import get_db_session
from ulakrss.schemas.feeds import EntryArchiveRead
from ulakrss.services.archive.service import enqueue_entry_archive
from ulakrss.services.archive.storage import (
    StorageBackend,
    StorageError,
    StorageNotFoundError,
    get_storage_backend,
)

router = APIRouter(prefix="/entries", tags=["archives"])


def get_archive_storage(settings: Settings = Depends(get_settings)) -> StorageBackend:
    """FastAPI dependency returning the configured StorageBackend (overrideable in tests)."""
    return get_storage_backend(settings)


async def _ensure_entry_accessible(
    session: AsyncSession,
    *,
    user_id: UUID,
    entry_id: UUID,
) -> Entry:
    stmt = (
        select(Entry)
        .join(
            Subscription,
            and_(
                Subscription.feed_id == Entry.feed_id,
                Subscription.user_id == user_id,
            ),
        )
        .where(Entry.id == entry_id)
    )
    entry = (await session.execute(stmt)).scalar_one_or_none()
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entry not found.")
    return entry


@router.post(
    "/{entry_id}/archive",
    response_model=EntryArchiveRead,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_entry_archive(
    entry_id: UUID,
    auth: AuthContext = Depends(require_scope("feeds:write")),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> EntryArchiveRead:
    """Queue (or reuse existing deduplicated) PDF archive for a subscribed entry."""
    await _ensure_entry_accessible(session, user_id=auth.user.id, entry_id=entry_id)
    archive = await enqueue_entry_archive(session, entry_id, fmt="pdf", settings=settings)
    return EntryArchiveRead.model_validate(archive)


@router.get("/{entry_id}/archive", response_model=EntryArchiveRead)
async def get_entry_archive_status(
    entry_id: UUID,
    auth: AuthContext = Depends(require_scope("feeds:read")),
    session: AsyncSession = Depends(get_db_session),
) -> EntryArchiveRead:
    """Fetch PDF archive metadata and status for a subscribed entry."""
    await _ensure_entry_accessible(session, user_id=auth.user.id, entry_id=entry_id)
    stmt = select(EntryArchive).where(
        EntryArchive.entry_id == entry_id,
        EntryArchive.format == "pdf",
    )
    archive = (await session.execute(stmt)).scalar_one_or_none()
    if archive is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Archive not found.")
    return EntryArchiveRead.model_validate(archive)


@router.get("/{entry_id}/archive/download")
async def download_entry_archive(
    entry_id: UUID,
    auth: AuthContext = Depends(require_scope("feeds:read")),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageBackend = Depends(get_archive_storage),
) -> Response:
    """Serve the archived PDF bytes for a subscribed entry."""
    await _ensure_entry_accessible(session, user_id=auth.user.id, entry_id=entry_id)
    stmt = select(EntryArchive).where(
        EntryArchive.entry_id == entry_id,
        EntryArchive.format == "pdf",
    )
    archive = (await session.execute(stmt)).scalar_one_or_none()
    if archive is None or archive.status != "completed" or not archive.storage_key:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Completed PDF archive not found for this entry.",
        )

    try:
        pdf_bytes = await storage.get_bytes(archive.storage_key)
    except StorageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Archived PDF file is missing from storage.",
        ) from exc
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="ulakrss-{entry_id}.pdf"',
            "Cache-Control": "private, max-age=3600",
        },
    )

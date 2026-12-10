"""Deduplicated multi-user PDF archive orchestration service."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.config import Settings, get_settings
from ulakrss.db.models import Entry, EntryArchive, Subscription
from ulakrss.services.archive.pdf import PDFRenderer, PDFRenderError, WeasyPrintRenderer
from ulakrss.services.archive.storage import (
    StorageBackend,
    StorageError,
    build_archive_storage_key,
    get_storage_backend,
)

logger = logging.getLogger(__name__)


async def enqueue_entry_archive(
    session: AsyncSession,
    entry_id: UUID,
    *,
    fmt: str = "pdf",
    settings: Settings | None = None,
    commit: bool = True,
) -> EntryArchive:
    """Create or reuse a deduplicated EntryArchive job keyed on (entry_id, format)."""
    cfg = settings or get_settings()
    stmt = select(EntryArchive).where(
        EntryArchive.entry_id == entry_id,
        EntryArchive.format == fmt,
    )
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing is not None:
        if existing.status in ("failed", "cancelled"):
            existing.status = "pending"
            existing.claim_token = None
            existing.claimed_at = None
            existing.lease_expires_at = None
            if commit:
                await session.commit()
                await session.refresh(existing)
        return existing

    archive = EntryArchive(
        entry_id=entry_id,
        format=fmt,
        storage_backend=cfg.archive_storage_backend.strip().lower(),
        status="pending",
    )
    session.add(archive)
    if commit:
        await session.commit()
        await session.refresh(archive)
    else:
        await session.flush()
    return archive


async def _finalize_archive(
    session: AsyncSession,
    *,
    archive_id: UUID,
    expected_token: UUID | None,
    status: str,
    storage_backend_name: str | None = None,
    storage_key: str | None = None,
    file_size_bytes: int | None = None,
) -> bool:
    """Persist an archive result only if this caller still owns the active generating claim."""
    token_clause = (
        EntryArchive.claim_token == expected_token
        if expected_token is not None
        else EntryArchive.claim_token.is_(None)
    )
    values: dict[str, Any] = {
        "status": status,
        "claim_token": None,
        "lease_expires_at": None,
    }
    if storage_backend_name is not None:
        values["storage_backend"] = storage_backend_name
    if storage_key is not None:
        values["storage_key"] = storage_key
    if file_size_bytes is not None:
        values["file_size_bytes"] = file_size_bytes

    res = await session.execute(
        update(EntryArchive)
        .where(
            EntryArchive.id == archive_id,
            EntryArchive.status == "generating",
            token_clause,
        )
        .values(**values)
    )
    if res.rowcount != 1:
        logger.warning(
            "Expired or superseded claim for archive=%s; discarding late result.",
            archive_id,
        )
        return False

    await session.commit()
    return True


async def process_entry_archive(
    session: AsyncSession,
    archive: EntryArchive,
    *,
    settings: Settings | None = None,
    storage: StorageBackend | None = None,
    renderer: PDFRenderer | None = None,
    claim_token: UUID | None = None,
) -> EntryArchive:
    """Render an Entry to PDF with WeasyPrint while enforcing claim lease ownership."""
    cfg = settings or get_settings()
    archive_id = archive.id
    entry_id = archive.entry_id
    archive_format = archive.format
    archive_status = archive.status
    expected_token = claim_token if claim_token is not None else archive.claim_token

    if archive_status == "pending" and expected_token is None:
        archive.status = "generating"
        await session.commit()

    entry = await session.get(Entry, entry_id)
    if entry is None:
        await _finalize_archive(
            session,
            archive_id=archive_id,
            expected_token=expected_token,
            status="failed",
        )
        await session.refresh(archive)
        return archive

    try:
        storage_backend = storage or get_storage_backend(cfg)
        pdf_renderer = renderer or WeasyPrintRenderer(cfg)

        pdf_bytes = await pdf_renderer.render_entry_pdf(entry)
        storage_key = build_archive_storage_key(entry.feed_id, entry.id, fmt=archive_format)
        size_bytes = await storage_backend.put_bytes(
            storage_key,
            pdf_bytes,
            content_type="application/pdf",
        )

        await _finalize_archive(
            session,
            archive_id=archive_id,
            expected_token=expected_token,
            status="completed",
            storage_backend_name=storage_backend.backend_name,
            storage_key=storage_key,
            file_size_bytes=size_bytes,
        )
        await session.refresh(archive)
        return archive

    except (PDFRenderError, StorageError, ValueError) as exc:
        await _finalize_archive(
            session,
            archive_id=archive_id,
            expected_token=expected_token,
            status="failed",
        )
        await session.refresh(archive)
        logger.warning("PDF archiving failed for entry=%s: %s", entry_id, exc)
        return archive
    except Exception:
        await _finalize_archive(
            session,
            archive_id=archive_id,
            expected_token=expected_token,
            status="failed",
        )
        await session.refresh(archive)
        logger.exception("Unexpected error archiving entry=%s", entry_id)
        return archive


async def cancel_entry_archive(
    session: AsyncSession,
    *,
    archive_id: UUID,
    user_id: UUID,
) -> tuple[EntryArchive | None, str]:
    """Cancel a pending or generating EntryArchive if the user is subscribed to its feed."""
    stmt = (
        select(EntryArchive)
        .join(Entry, Entry.id == EntryArchive.entry_id)
        .join(
            Subscription,
            (Subscription.feed_id == Entry.feed_id) & (Subscription.user_id == user_id),
        )
        .where(EntryArchive.id == archive_id)
    )
    archive = (await session.execute(stmt)).scalar_one_or_none()
    if archive is None:
        return None, "not_found"
    if archive.status in ("completed", "failed"):
        return archive, "already_terminal"
    if archive.status == "cancelled":
        return archive, "already_cancelled"

    archive.status = "cancelled"
    archive.claim_token = None
    archive.claimed_at = None
    archive.lease_expires_at = None
    await session.commit()
    await session.refresh(archive)
    return archive, "cancelled"

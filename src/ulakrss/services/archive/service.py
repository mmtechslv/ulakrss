"""Deduplicated multi-user PDF archive orchestration service."""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.config import Settings, get_settings
from ulakrss.db.models import Entry, EntryArchive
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
        if existing.status == "failed":
            existing.status = "pending"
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


async def process_entry_archive(
    session: AsyncSession,
    archive: EntryArchive,
    *,
    settings: Settings | None = None,
    storage: StorageBackend | None = None,
    renderer: PDFRenderer | None = None,
) -> EntryArchive:
    """Render an Entry to PDF with WeasyPrint and persist it to the configured storage backend."""
    cfg = settings or get_settings()
    entry = await session.get(Entry, archive.entry_id)
    if entry is None:
        archive.status = "failed"
        await session.commit()
        return archive

    try:
        storage_backend = storage or get_storage_backend(cfg)
        pdf_renderer = renderer or WeasyPrintRenderer(cfg)

        pdf_bytes = await pdf_renderer.render_entry_pdf(entry)
        storage_key = build_archive_storage_key(entry.feed_id, entry.id, fmt=archive.format)
        size_bytes = await storage_backend.put_bytes(
            storage_key,
            pdf_bytes,
            content_type="application/pdf",
        )

        archive.storage_backend = storage_backend.backend_name
        archive.storage_key = storage_key
        archive.file_size_bytes = size_bytes
        archive.status = "completed"
        await session.commit()
        await session.refresh(archive)
        return archive

    except (PDFRenderError, StorageError, ValueError) as exc:
        archive.status = "failed"
        await session.commit()
        logger.warning("PDF archiving failed for entry=%s: %s", archive.entry_id, exc)
        return archive
    except Exception:
        archive.status = "failed"
        await session.commit()
        logger.exception("Unexpected error archiving entry=%s", archive.entry_id)
        return archive

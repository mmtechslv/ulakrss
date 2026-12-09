"""Database-backed worker job claiming for SQLite and PostgreSQL (no Redis)."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.db.models import DashboardSnapshot, EntryArchive, Feed, utcnow


async def claim_due_feeds(
    session: AsyncSession,
    *,
    limit: int = 10,
    lease_seconds: int = 300,
    now: datetime | None = None,
) -> list[Feed]:
    """Claim feeds due for polling using SKIP LOCKED on PostgreSQL and plain SELECT on SQLite."""
    current_time = now or utcnow()
    dialect_name = session.get_bind().dialect.name

    stmt = (
        select(Feed)
        .where(Feed.next_fetch_at <= current_time)
        .order_by(Feed.next_fetch_at.asc())
        .limit(limit)
    )
    if dialect_name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    result = await session.execute(stmt)
    feeds = list(result.scalars().all())

    # Reserve a temporary lease so other workers do not re-claim the same feeds while fetching.
    lease_until = current_time + timedelta(seconds=lease_seconds)
    for feed in feeds:
        feed.next_fetch_at = lease_until

    if feeds:
        await session.commit()

    return feeds


async def claim_pending_snapshots(
    session: AsyncSession,
    *,
    limit: int = 5,
) -> list[DashboardSnapshot]:
    """Claim pending dashboard snapshots using SKIP LOCKED on PG and plain SELECT on SQLite."""
    dialect_name = session.get_bind().dialect.name

    stmt = (
        select(DashboardSnapshot)
        .where(DashboardSnapshot.status == "pending")
        .order_by(DashboardSnapshot.created_at.asc())
        .limit(limit)
    )
    if dialect_name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    snapshots = list((await session.execute(stmt)).scalars().all())
    for snap in snapshots:
        snap.status = "generating"

    if snapshots:
        await session.commit()

    return snapshots


async def claim_pending_archives(
    session: AsyncSession,
    *,
    limit: int = 5,
) -> list[EntryArchive]:
    """Claim pending PDF archive jobs using SKIP LOCKED on PG and plain SELECT on SQLite."""
    dialect_name = session.get_bind().dialect.name

    stmt = (
        select(EntryArchive)
        .where(EntryArchive.status == "pending")
        .order_by(EntryArchive.created_at.asc())
        .limit(limit)
    )
    if dialect_name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    archives = list((await session.execute(stmt)).scalars().all())
    for archive in archives:
        archive.status = "generating"

    if archives:
        await session.commit()

    return archives

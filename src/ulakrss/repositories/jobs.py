"""Database-backed worker job claiming, feed lease locks, and stale-job recovery."""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, not_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.db.models import DashboardSnapshot, EntryArchive, Feed, utcnow


async def claim_due_feeds(
    session: AsyncSession,
    *,
    limit: int = 10,
    lease_seconds: int = 300,
    now: datetime | None = None,
) -> list[Feed]:
    """Claim feeds due for polling using SKIP LOCKED on PostgreSQL and a shared fetch lease."""
    current_time = now or utcnow()
    dialect_name = session.get_bind().dialect.name

    stmt = (
        select(Feed)
        .where(
            Feed.next_fetch_at <= current_time,
            or_(
                Feed.fetch_locked_until.is_(None),
                Feed.fetch_locked_until <= current_time,
            ),
        )
        .order_by(Feed.next_fetch_at.asc())
        .limit(limit)
    )
    if dialect_name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    feeds = list((await session.execute(stmt)).scalars().all())
    lease_until = current_time + timedelta(seconds=lease_seconds)
    for feed in feeds:
        feed.fetch_locked_until = lease_until

    if feeds:
        await session.commit()

    return feeds


async def claim_feed_for_manual_refresh(
    session: AsyncSession,
    feed_id: UUID,
    *,
    lease_seconds: int = 300,
    now: datetime | None = None,
) -> tuple[Feed | None, str | None, str | None]:
    """Claim a shared feed for manual refresh while honoring backoff and active leases."""
    current_time = now or utcnow()
    dialect_name = session.get_bind().dialect.name

    stmt = select(Feed).where(Feed.id == feed_id)
    if dialect_name == "postgresql":
        stmt = stmt.with_for_update()

    feed = (await session.execute(stmt)).scalar_one_or_none()
    if feed is None:
        return None, "not_found", "Feed not found."

    if feed.failure_count > 0 and feed.next_fetch_at > current_time:
        return (
            None,
            "backoff",
            f"Feed is in upstream backoff until {feed.next_fetch_at.isoformat()}.",
        )

    if feed.fetch_locked_until is not None and feed.fetch_locked_until > current_time:
        return None, "in_progress", "Feed refresh is already in progress."

    lease_until = current_time + timedelta(seconds=lease_seconds)
    claim_res = await session.execute(
        update(Feed)
        .where(
            Feed.id == feed_id,
            or_(
                Feed.fetch_locked_until.is_(None),
                Feed.fetch_locked_until <= current_time,
            ),
            not_(and_(Feed.failure_count > 0, Feed.next_fetch_at > current_time)),
        )
        .values(fetch_locked_until=lease_until)
    )
    if claim_res.rowcount != 1:
        await session.rollback()
        fresh = await session.get(Feed, feed_id)
        if fresh is not None and fresh.failure_count > 0 and fresh.next_fetch_at > current_time:
            return (
                None,
                "backoff",
                f"Feed is in upstream backoff until {fresh.next_fetch_at.isoformat()}.",
            )
        return None, "in_progress", "Feed refresh is already in progress."

    await session.commit()
    await session.refresh(feed)
    return feed, None, None


async def claim_pending_snapshots(
    session: AsyncSession,
    *,
    limit: int = 5,
    lease_seconds: int = 900,
    now: datetime | None = None,
) -> list[DashboardSnapshot]:
    """Claim pending dashboard snapshots with claim-time lease tokens."""
    current_time = now or utcnow()
    lease_until = current_time + timedelta(seconds=max(1, lease_seconds))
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
        snap.claim_token = uuid4()
        snap.claimed_at = current_time
        snap.lease_expires_at = lease_until

    if snapshots:
        await session.commit()

    return snapshots


async def claim_pending_archives(
    session: AsyncSession,
    *,
    limit: int = 5,
    lease_seconds: int = 900,
    now: datetime | None = None,
) -> list[EntryArchive]:
    """Claim pending PDF archive jobs with claim-time lease tokens."""
    current_time = now or utcnow()
    lease_until = current_time + timedelta(seconds=max(1, lease_seconds))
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
        archive.claim_token = uuid4()
        archive.claimed_at = current_time
        archive.lease_expires_at = lease_until

    if archives:
        await session.commit()

    return archives


async def reclaim_stale_jobs(
    session: AsyncSession,
    *,
    stale_after_seconds: int = 900,
    now: datetime | None = None,
) -> tuple[int, int]:
    """Mark generating jobs whose claim lease expired as failed and clear claim ownership."""
    current_time = now or utcnow()
    fallback_cutoff = current_time - timedelta(seconds=max(1, stale_after_seconds))
    dialect_name = session.get_bind().dialect.name

    snap_stmt = select(DashboardSnapshot).where(
        DashboardSnapshot.status == "generating",
        or_(
            DashboardSnapshot.lease_expires_at <= current_time,
            and_(
                DashboardSnapshot.lease_expires_at.is_(None),
                DashboardSnapshot.created_at <= fallback_cutoff,
            ),
        ),
    )
    arch_stmt = select(EntryArchive).where(
        EntryArchive.status == "generating",
        or_(
            EntryArchive.lease_expires_at <= current_time,
            and_(
                EntryArchive.lease_expires_at.is_(None),
                EntryArchive.created_at <= fallback_cutoff,
            ),
        ),
    )
    if dialect_name == "postgresql":
        snap_stmt = snap_stmt.with_for_update(skip_locked=True)
        arch_stmt = arch_stmt.with_for_update(skip_locked=True)

    stale_snapshots = list((await session.execute(snap_stmt)).scalars().all())
    for snap in stale_snapshots:
        snap.status = "failed"
        snap.claim_token = None
        snap.lease_expires_at = None
        if not snap.content_json:
            snap.content_json = {
                "error": "Timed out while generating; worker lease expired.",
            }

    stale_archives = list((await session.execute(arch_stmt)).scalars().all())
    for archive in stale_archives:
        archive.status = "failed"
        archive.claim_token = None
        archive.lease_expires_at = None

    if stale_snapshots or stale_archives:
        await session.commit()

    return len(stale_snapshots), len(stale_archives)

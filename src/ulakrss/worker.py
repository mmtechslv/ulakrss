"""Background worker entrypoint (`python -m ulakrss.worker`)."""

from __future__ import annotations

import asyncio
import logging
import signal
from contextlib import suppress

from ulakrss.config import Settings, get_settings
from ulakrss.db.models import DashboardSnapshot, EntryArchive, Feed
from ulakrss.db.session import DatabaseManager
from ulakrss.repositories.jobs import (
    claim_due_feeds,
    claim_pending_archives,
    claim_pending_snapshots,
    reclaim_stale_jobs,
)
from ulakrss.services.ai.dashboards import enqueue_due_scheduled_dashboards, generate_snapshot
from ulakrss.services.ai.llm import LLMClient
from ulakrss.services.archive.pdf import PDFRenderer
from ulakrss.services.archive.service import process_entry_archive
from ulakrss.services.archive.storage import StorageBackend
from ulakrss.services.poller import PollResult, poll_feed

logger = logging.getLogger("ulakrss.worker")


async def run_poll_cycle(
    db: DatabaseManager,
    *,
    settings: Settings | None = None,
) -> list[PollResult]:
    """Claim one batch of due feeds and poll each politely."""
    cfg = settings or get_settings()
    async with db.session_factory() as claim_session:
        feeds = await claim_due_feeds(claim_session, limit=cfg.feed_fetch_batch_size)

    if not feeds:
        return []

    results: list[PollResult] = []
    for claimed_feed in feeds:
        async with db.session_factory() as poll_session:
            feed = await poll_session.get(Feed, claimed_feed.id)
            if feed is None:
                continue
            try:
                result = await poll_feed(poll_session, feed, settings=cfg)
            except Exception:
                await poll_session.rollback()
                fresh = await poll_session.get(Feed, claimed_feed.id)
                if fresh is not None:
                    fresh.fetch_locked_until = None
                    await poll_session.commit()
                raise
            results.append(result)
            logger.info(
                "Polled feed=%s status=%s new_entries=%d",
                feed.url,
                result.status,
                result.new_entries,
            )
    return results


async def run_dashboard_cycle(
    db: DatabaseManager,
    *,
    settings: Settings | None = None,
    llm_client: LLMClient | None = None,
    batch_size: int = 5,
) -> list[DashboardSnapshot]:
    """Enqueue due scheduled dashboards and generate pending dashboard snapshots."""
    cfg = settings or get_settings()

    async with db.session_factory() as sched_session:
        enqueued = await enqueue_due_scheduled_dashboards(sched_session)
        if enqueued:
            logger.info("Enqueued %d scheduled dashboard snapshot(s).", len(enqueued))

    async with db.session_factory() as claim_session:
        claimed = await claim_pending_snapshots(
            claim_session,
            limit=batch_size,
            lease_seconds=cfg.worker_stale_job_seconds,
        )

    if not claimed:
        return []

    processed: list[DashboardSnapshot] = []
    for claimed_snap in claimed:
        async with db.session_factory() as gen_session:
            snapshot = await gen_session.get(DashboardSnapshot, claimed_snap.id)
            if snapshot is None:
                continue
            result = await generate_snapshot(
                gen_session,
                snapshot,
                settings=cfg,
                llm_client=llm_client,
                claim_token=claimed_snap.claim_token,
            )
            processed.append(result)
            logger.info(
                "Processed snapshot=%s dashboard=%s status=%s",
                result.id,
                result.dashboard_id,
                result.status,
            )
    return processed


async def run_archive_cycle(
    db: DatabaseManager,
    *,
    settings: Settings | None = None,
    storage: StorageBackend | None = None,
    renderer: PDFRenderer | None = None,
    batch_size: int = 5,
) -> list[EntryArchive]:
    """Claim pending PDF archive jobs and render/store them."""
    cfg = settings or get_settings()
    async with db.session_factory() as claim_session:
        claimed = await claim_pending_archives(
            claim_session,
            limit=batch_size,
            lease_seconds=cfg.worker_stale_job_seconds,
        )

    if not claimed:
        return []

    processed: list[EntryArchive] = []
    for claimed_archive in claimed:
        async with db.session_factory() as work_session:
            archive = await work_session.get(EntryArchive, claimed_archive.id)
            if archive is None:
                continue
            result = await process_entry_archive(
                work_session,
                archive,
                settings=cfg,
                storage=storage,
                renderer=renderer,
                claim_token=claimed_archive.claim_token,
            )
            processed.append(result)
            logger.info(
                "Processed archive=%s entry=%s status=%s",
                result.id,
                result.entry_id,
                result.status,
            )
    return processed


async def run_reclaim_cycle(
    db: DatabaseManager,
    *,
    settings: Settings | None = None,
) -> tuple[int, int]:
    """Fail snapshots and archives left stuck in 'generating' by crashed workers."""
    cfg = settings or get_settings()
    async with db.session_factory() as session:
        reclaimed_snapshots, reclaimed_archives = await reclaim_stale_jobs(
            session,
            stale_after_seconds=cfg.worker_stale_job_seconds,
        )
    if reclaimed_snapshots or reclaimed_archives:
        logger.warning(
            "Reclaimed stale worker jobs: snapshots=%d archives=%d",
            reclaimed_snapshots,
            reclaimed_archives,
        )
    return reclaimed_snapshots, reclaimed_archives


async def run_worker_forever(settings: Settings | None = None) -> None:
    """Run the background worker loop (RSS polling + AI dashboard generation) until stopped."""
    cfg = settings or get_settings()
    db = DatabaseManager(cfg)
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    logger.info(
        "UlakRSS worker started (poll_interval=%ss, batch_size=%s)",
        cfg.worker_poll_interval_seconds,
        cfg.feed_fetch_batch_size,
    )

    try:
        while not stop_event.is_set():
            has_backlog = False
            try:
                await run_reclaim_cycle(db, settings=cfg)
            except Exception:
                logger.exception("Unhandled error during worker stale-job reclaim cycle.")

            try:
                poll_results = await run_poll_cycle(db, settings=cfg)
                if len(poll_results) >= cfg.feed_fetch_batch_size:
                    has_backlog = True
            except Exception:
                logger.exception("Unhandled error during worker feed poll cycle.")

            try:
                snap_results = await run_dashboard_cycle(db, settings=cfg)
                if len(snap_results) >= 5:
                    has_backlog = True
            except Exception:
                logger.exception("Unhandled error during worker dashboard cycle.")

            try:
                archive_results = await run_archive_cycle(db, settings=cfg)
                if len(archive_results) >= 5:
                    has_backlog = True
            except Exception:
                logger.exception("Unhandled error during worker archive cycle.")

            if has_backlog:
                continue

            with suppress(TimeoutError):
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=cfg.worker_poll_interval_seconds,
                )
    finally:
        logger.info("UlakRSS worker shutting down.")
        await db.dispose()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    asyncio.run(run_worker_forever())


if __name__ == "__main__":
    main()

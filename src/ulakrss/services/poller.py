"""Polite, SSRF-safe RSS/Atom feed poller with ETag/304 and exponential backoff."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.config import Settings, get_settings
from ulakrss.core.ssrf import ResolverFn, ResponseTooLargeError, SSRFBlockedError, safe_fetch
from ulakrss.db.models import Entry, Feed, Subscription, utcnow
from ulakrss.services.archive.service import enqueue_entry_archive
from ulakrss.services.feed_parser import parse_feed_document
from ulakrss.services.tagging import tag_entry_for_global_ingestion

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PollResult:
    feed_id: str
    status: str  # "updated" | "not_modified" | "error" | "backoff" | "in_progress"
    new_entries: int = 0
    http_status: int | None = None
    error: str | None = None


def compute_backoff_delta(
    failure_count: int,
    *,
    base_minutes: int,
    max_minutes: int,
    retry_after_header: str | None = None,
) -> timedelta:
    """Compute exponential backoff delay, honoring numeric Retry-After when larger."""
    exponent = max(0, min(failure_count - 1, 10))
    backoff_minutes = min(base_minutes * (2**exponent), max_minutes)
    delay_seconds = backoff_minutes * 60

    if retry_after_header:
        try:
            retry_after_seconds = int(retry_after_header.strip())
            if retry_after_seconds > 0:
                delay_seconds = min(
                    max(delay_seconds, retry_after_seconds),
                    max_minutes * 60,
                )
        except ValueError:
            pass

    return timedelta(seconds=delay_seconds)


async def poll_feed(
    session: AsyncSession,
    feed: Feed,
    *,
    settings: Settings | None = None,
    client: httpx.AsyncClient | None = None,
    resolver: ResolverFn | None = None,
    now: datetime | None = None,
) -> PollResult:
    """Fetch a single feed politely, persist sanitized new entries, and update scheduling."""
    cfg = settings or get_settings()
    current_time = now or utcnow()

    headers: dict[str, str] = {
        "User-Agent": cfg.http_user_agent,
        "Accept": (
            "application/rss+xml, application/atom+xml, "
            "application/xml, text/xml;q=0.9, */*;q=0.8"
        ),
    }
    if feed.etag:
        headers["If-None-Match"] = feed.etag
    if feed.last_modified:
        headers["If-Modified-Since"] = feed.last_modified

    try:
        response = await safe_fetch(
            feed.url,
            headers=headers,
            timeout_seconds=cfg.http_timeout_seconds,
            max_redirects=cfg.http_max_redirects,
            max_bytes=cfg.http_max_response_bytes,
            client=client,
            resolver=resolver,
        )
    except (httpx.HTTPError, SSRFBlockedError, ResponseTooLargeError) as exc:
        feed.failure_count += 1
        feed.last_fetched_at = current_time
        feed.next_fetch_at = current_time + compute_backoff_delta(
            feed.failure_count,
            base_minutes=cfg.feed_default_refresh_minutes,
            max_minutes=cfg.feed_max_backoff_minutes,
        )
        feed.fetch_locked_until = None
        await session.commit()
        logger.warning("Feed poll failed for %s: %s", feed.url, exc)
        return PollResult(feed_id=str(feed.id), status="error", error=str(exc))

    if response.status_code == 304:
        feed.failure_count = 0
        feed.last_fetched_at = current_time
        feed.next_fetch_at = current_time + timedelta(minutes=cfg.feed_default_refresh_minutes)
        feed.fetch_locked_until = None
        if response.headers.get("etag"):
            feed.etag = response.headers["etag"][:512]
        if response.headers.get("last-modified"):
            feed.last_modified = response.headers["last-modified"][:128]
        await session.commit()
        return PollResult(feed_id=str(feed.id), status="not_modified", http_status=304)

    if response.status_code == 429 or response.status_code >= 400:
        feed.failure_count += 1
        feed.last_fetched_at = current_time
        feed.next_fetch_at = current_time + compute_backoff_delta(
            feed.failure_count,
            base_minutes=cfg.feed_default_refresh_minutes,
            max_minutes=cfg.feed_max_backoff_minutes,
            retry_after_header=response.headers.get("retry-after"),
        )
        feed.fetch_locked_until = None
        await session.commit()
        logger.warning(
            "Feed poll HTTP %s for %s (failures=%s)",
            response.status_code,
            feed.url,
            feed.failure_count,
        )
        return PollResult(
            feed_id=str(feed.id),
            status="error",
            http_status=response.status_code,
            error=f"HTTP {response.status_code}",
        )

    parsed = parse_feed_document(response.content, now=current_time)

    if parsed.title:
        feed.title = parsed.title
    if parsed.site_url:
        feed.site_url = parsed.site_url
    if response.headers.get("etag"):
        feed.etag = response.headers["etag"][:512]
    if response.headers.get("last-modified"):
        feed.last_modified = response.headers["last-modified"][:128]

    new_entries: list[Entry] = []
    if parsed.entries:
        candidate_guids = [item.guid for item in parsed.entries]
        existing_stmt = select(Entry.guid).where(
            Entry.feed_id == feed.id,
            Entry.guid.in_(candidate_guids),
        )
        existing_guids = set((await session.execute(existing_stmt)).scalars().all())

        for item in parsed.entries:
            if item.guid in existing_guids:
                continue
            entry = Entry(
                feed_id=feed.id,
                guid=item.guid,
                title=item.title,
                url=item.url,
                author=item.author,
                content_html=item.content_html,
                content_text=item.content_text,
                published_at=item.published_at,
            )
            await tag_entry_for_global_ingestion(session, entry, settings=cfg)
            session.add(entry)
            new_entries.append(entry)

    if new_entries:
        await session.flush()
        should_auto_archive = cfg.archive_global_auto_enabled
        if not should_auto_archive:
            sub_archive_stmt = (
                select(Subscription.id)
                .where(
                    Subscription.feed_id == feed.id,
                    Subscription.auto_archive_enabled.is_(True),
                )
                .limit(1)
            )
            should_auto_archive = (
                await session.execute(sub_archive_stmt)
            ).scalar_one_or_none() is not None

        if should_auto_archive:
            for entry in new_entries:
                await enqueue_entry_archive(
                    session,
                    entry.id,
                    fmt="pdf",
                    settings=cfg,
                    commit=False,
                )

    feed.failure_count = 0
    feed.last_fetched_at = current_time
    feed.next_fetch_at = current_time + timedelta(minutes=cfg.feed_default_refresh_minutes)
    feed.fetch_locked_until = None
    await session.commit()

    return PollResult(
        feed_id=str(feed.id),
        status="updated",
        new_entries=len(new_entries),
        http_status=response.status_code,
    )

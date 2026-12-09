"""Tests for polite RSS/Atom polling (ETag, 304, deduplication, exponential backoff)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.config import Settings
from ulakrss.db.models import Entry, Feed
from ulakrss.repositories.jobs import claim_due_feeds
from ulakrss.services.poller import poll_feed

SAMPLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Ulak Test Feed</title>
    <link>https://blog.example.com</link>
    <description>Sample RSS feed</description>
    <item>
      <guid>post-1</guid>
      <title>First Post</title>
      <link>https://blog.example.com/1</link>
      <author>Alice</author>
      <description><![CDATA[
        <p>Hello!</p>
        <script>alert('xss')</script>
        <img src="https://t.example/p.gif" width="1" height="1"/>
      ]]></description>
      <pubDate>Tue, 08 Dec 2026 10:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""


async def _public_resolver(_host: str, _port: int) -> list[str]:
    return ["93.184.216.34"]


async def test_polite_polling_etag_304_and_sanitization(
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    feed = Feed(url="https://blog.example.com/rss.xml", next_fetch_at=now - timedelta(minutes=1))
    db_session.add(feed)
    await db_session.commit()

    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        if request.headers.get("if-none-match") == '"v1-etag"':
            return httpx.Response(304, headers={"ETag": '"v1-etag"'})
        return httpx.Response(
            200,
            content=SAMPLE_RSS,
            headers={
                "Content-Type": "application/rss+xml",
                "ETag": '"v1-etag"',
                "Last-Modified": "Tue, 08 Dec 2026 10:00:00 GMT",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        # Claim due feed
        claimed = await claim_due_feeds(db_session, limit=5, now=now)
        assert len(claimed) == 1
        assert claimed[0].id == feed.id

        # Poll 1: 200 OK ingests sanitized entry and saves ETag / Last-Modified
        res1 = await poll_feed(
            db_session,
            claimed[0],
            settings=test_settings,
            client=http_client,
            resolver=_public_resolver,
            now=now,
        )
        assert res1.status == "updated"
        assert res1.new_entries == 1

        entries = (
            (await db_session.execute(select(Entry).where(Entry.feed_id == feed.id)))
            .scalars()
            .all()
        )
        assert len(entries) == 1
        assert "<script" not in entries[0].content_html
        assert "t.example" not in entries[0].content_html
        assert entries[0].content_text == "Hello!"
        assert claimed[0].etag == '"v1-etag"'
        assert claimed[0].title == "Ulak Test Feed"

        # Poll 2: sends If-None-Match + If-Modified-Since and handles 304 Not Modified
        res2 = await poll_feed(
            db_session,
            claimed[0],
            settings=test_settings,
            client=http_client,
            resolver=_public_resolver,
            now=now + timedelta(minutes=20),
        )
        assert res2.status == "not_modified"
        assert res2.http_status == 304
        assert seen_headers[1]["if-none-match"] == '"v1-etag"'
        assert seen_headers[1]["if-modified-since"] == "Tue, 08 Dec 2026 10:00:00 GMT"


async def test_poller_exponential_backoff_on_429_and_500(
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    feed = Feed(url="https://flaky.example.com/rss.xml", next_fetch_at=now)
    db_session.add(feed)
    await db_session.commit()

    responses = [
        httpx.Response(429, headers={"Retry-After": "1800"}),
        httpx.Response(503),
    ]

    def handler(_request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        res1 = await poll_feed(
            db_session,
            feed,
            settings=test_settings,
            client=http_client,
            resolver=_public_resolver,
            now=now,
        )
        assert res1.status == "error"
        assert res1.http_status == 429
        assert feed.failure_count == 1
        # Honored Retry-After (1800s = 30m > 15m default)
        assert feed.next_fetch_at == now + timedelta(seconds=1800)

        res2 = await poll_feed(
            db_session,
            feed,
            settings=test_settings,
            client=http_client,
            resolver=_public_resolver,
            now=now + timedelta(minutes=30),
        )
        assert res2.status == "error"
        assert res2.http_status == 503
        assert feed.failure_count == 2
        # Exponential backoff: 15m * 2^(2-1) = 30m
        assert feed.next_fetch_at == now + timedelta(minutes=60)

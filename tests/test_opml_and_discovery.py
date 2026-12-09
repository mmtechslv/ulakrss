"""Tests for OPML 2.0 import/export, SSRF-safe feed discovery, and bulk mark-as-read."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import make_session_headers
from ulakrss.api.v1.subscriptions import get_feed_discoverer
from ulakrss.config import Settings
from ulakrss.db.models import Entry, Feed, User
from ulakrss.services.discovery import discover_feeds_from_url
from ulakrss.services.opml import OPMLParseError, parse_opml

SAMPLE_OPML = """<?xml version="1.0" encoding="UTF-8"?>
<opml version="2.0">
  <head><title>Export</title></head>
  <body>
    <outline text="Tech" title="Tech">
      <outline type="rss" text="Tech Blog" xmlUrl="https://tech.example.com/feed.xml" />
      <outline type="rss" text="Internal SSRF" xmlUrl="http://169.254.169.254/feed.xml" />
    </outline>
    <outline type="rss" text="Top News" xmlUrl="https://news.example.com/rss" />
  </body>
</opml>
"""


def test_parse_opml_rejects_xxe_doctype() -> None:
    xxe = '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><opml/>'
    try:
        parse_opml(xxe)
    except OPMLParseError as exc:
        assert "DTD" in str(exc) or "ENTITY" in str(exc)
    else:
        raise AssertionError("Expected OPMLParseError for DTD/ENTITY payload")


async def test_opml_import_and_export_roundtrip(
    client: httpx.AsyncClient,
    test_settings: Settings,
    alice: User,
) -> None:
    headers = make_session_headers(test_settings, alice)

    # First import: 2 valid feeds imported, 1 SSRF rejected
    res = await client.post(
        "/api/v1/subscriptions/import/opml",
        json={"opml_xml": SAMPLE_OPML},
        headers=headers,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["imported"] == 2
    assert body["skipped_existing"] == 0
    assert body["rejected_ssrf"] == 1
    assert len(body["errors"]) == 1

    # Second import skips already-subscribed feeds
    res2 = await client.post(
        "/api/v1/subscriptions/import/opml",
        json={"opml_xml": SAMPLE_OPML},
        headers=headers,
    )
    assert res2.status_code == 200
    assert res2.json()["imported"] == 0
    assert res2.json()["skipped_existing"] == 2

    # Export OPML and verify round-trip parsing
    export_resp = await client.get("/api/v1/subscriptions/export/opml", headers=headers)
    assert export_resp.status_code == 200
    assert "application/xml" in export_resp.headers["content-type"]

    exported_items = parse_opml(export_resp.text)
    exported_urls = {item.url: item.category for item in exported_items}
    assert exported_urls == {
        "https://tech.example.com/feed.xml": "Tech",
        "https://news.example.com/rss": None,
    }


async def test_feed_auto_discovery_html_and_direct_rss(
    app: FastAPI,
    client: httpx.AsyncClient,
    test_settings: Settings,
    alice: User,
) -> None:
    async def public_resolver(host: str, _port: int) -> list[str]:
        if host.endswith(".example.com"):
            return ["93.184.216.34"]
        return ["127.0.0.1"]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/blog":
            html = """
            <html><head>
              <link rel="alternate" type="application/rss+xml" title="Main RSS" href="/rss.xml">
              <link rel="alternate" type="application/atom+xml" title="Atom" href="https://site.example.com/atom.xml">
              <link rel="alternate" type="application/rss+xml" title="Evil" href="http://127.0.0.1/secret.xml">
            </head><body>Hello</body></html>
            """
            return httpx.Response(200, text=html, headers={"Content-Type": "text/html"})
        return httpx.Response(
            200,
            text="<rss version='2.0'><channel><title>Direct</title></channel></rss>",
            headers={"Content-Type": "application/rss+xml"},
        )

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def _discoverer(url: str):
        return await discover_feeds_from_url(url, client=mock_http, resolver=public_resolver)

    app.dependency_overrides[get_feed_discoverer] = lambda: _discoverer
    headers = make_session_headers(test_settings, alice)

    # HTML discovery extracts relative & absolute public feeds and filters SSRF links
    resp = await client.post(
        "/api/v1/subscriptions/discover",
        json={"url": "https://site.example.com/blog"},
        headers=headers,
    )
    assert resp.status_code == 200
    urls = [item["url"] for item in resp.json()]
    assert urls == [
        "https://site.example.com/rss.xml",
        "https://site.example.com/atom.xml",
    ]

    # Direct RSS URL returns itself
    direct = await client.post(
        "/api/v1/subscriptions/discover",
        json={"url": "https://site.example.com/rss.xml"},
        headers=headers,
    )
    assert direct.status_code == 200
    assert direct.json()[0]["url"] == "https://site.example.com/rss.xml"

    # SSRF target returns 400
    blocked = await client.post(
        "/api/v1/subscriptions/discover",
        json={"url": "http://169.254.169.254/latest/meta-data/"},
        headers=headers,
    )
    assert blocked.status_code == 400
    await mock_http.aclose()


async def test_bulk_mark_read_with_category_and_before_filters(
    client: httpx.AsyncClient,
    test_settings: Settings,
    db_session: AsyncSession,
    alice: User,
    bob: User,
) -> None:
    alice_headers = make_session_headers(test_settings, alice)
    bob_headers = make_session_headers(test_settings, bob)

    await client.post(
        "/api/v1/subscriptions",
        json={"url": "https://tech.example.com/rss.xml", "category": "Tech"},
        headers=alice_headers,
    )
    await client.post(
        "/api/v1/subscriptions",
        json={"url": "https://world.example.com/rss.xml", "category": "World"},
        headers=alice_headers,
    )
    await client.post(
        "/api/v1/subscriptions",
        json={"url": "https://tech.example.com/rss.xml", "category": "Tech"},
        headers=bob_headers,
    )

    tech_feed = (
        await db_session.execute(select(Feed).where(Feed.url == "https://tech.example.com/rss.xml"))
    ).scalar_one()
    world_feed = (
        await db_session.execute(select(Feed).where(Feed.url == "https://world.example.com/rss.xml"))
    ).scalar_one()

    base = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    db_session.add_all(
        [
            Entry(
                feed_id=tech_feed.id,
                guid="t1",
                title="Tech 1",
                content_html="",
                content_text="t1",
                published_at=base,
            ),
            Entry(
                feed_id=tech_feed.id,
                guid="t2",
                title="Tech 2",
                content_html="",
                content_text="t2",
                published_at=base + timedelta(hours=2),
            ),
            Entry(
                feed_id=world_feed.id,
                guid="w1",
                title="World 1",
                content_html="",
                content_text="w1",
                published_at=base,
            ),
        ]
    )
    await db_session.commit()

    # Alice marks Tech entries up to base + 1h as read -> only t1 marked
    resp = await client.post(
        "/api/v1/entries/mark-read",
        json={"category": "Tech", "before": (base + timedelta(hours=1)).isoformat()},
        headers=alice_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["updated_count"] == 1

    # Alice now has 2 unread (t2, w1); Bob still has 2 unread (t1, t2)
    alice_unread = await client.get(
        "/api/v1/entries", params={"unread_only": True}, headers=alice_headers
    )
    assert len(alice_unread.json()["items"]) == 2

    bob_unread = await client.get(
        "/api/v1/entries", params={"unread_only": True}, headers=bob_headers
    )
    assert len(bob_unread.json()["items"]) == 2

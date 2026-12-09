"""Tests for manual subscription feed refresh and unread/starred entry statistics."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import make_session_headers
from ulakrss.api.v1.subscriptions import get_feed_poller
from ulakrss.config import Settings
from ulakrss.db.models import Entry, Feed, User
from ulakrss.services.poller import PollResult, poll_feed


async def test_manual_subscription_refresh_and_user_isolation(
    app: FastAPI,
    client: httpx.AsyncClient,
    test_settings: Settings,
    alice: User,
    bob: User,
) -> None:
    alice_headers = make_session_headers(test_settings, alice)
    bob_headers = make_session_headers(test_settings, bob)

    sub_resp = await client.post(
        "/api/v1/subscriptions",
        json={"url": "https://manual.example.com/rss.xml", "category": "Tech"},
        headers=alice_headers,
    )
    assert sub_resp.status_code == 201
    sub_id = sub_resp.json()["id"]

    rss_xml = b"""<?xml version="1.0"?>
    <rss version="2.0"><channel><title>Manual Feed</title>
      <item><guid>m1</guid><title>Fresh Post</title><link>https://manual.example.com/1</link></item>
    </channel></rss>
    """

    async def public_resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    mock_http = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, content=rss_xml, headers={"ETag": '"m-v1"'})
        )
    )

    async def _poller(session: AsyncSession, feed: Feed, settings: Settings) -> PollResult:
        return await poll_feed(
            session,
            feed,
            settings=settings,
            client=mock_http,
            resolver=public_resolver,
        )

    app.dependency_overrides[get_feed_poller] = lambda: _poller

    # Bob cannot refresh Alice's subscription
    assert (
        await client.post(f"/api/v1/subscriptions/{sub_id}/refresh", headers=bob_headers)
    ).status_code == 404

    # Alice refreshes -> ingests 1 entry immediately
    refresh = await client.post(f"/api/v1/subscriptions/{sub_id}/refresh", headers=alice_headers)
    assert refresh.status_code == 200
    body = refresh.json()
    assert body["status"] == "updated"
    assert body["new_entries"] == 1
    assert body["http_status"] == 200
    await mock_http.aclose()


async def test_entry_stats_counters_per_feed_category_and_isolation(
    client: httpx.AsyncClient,
    test_settings: Settings,
    db_session: AsyncSession,
    alice: User,
    bob: User,
) -> None:
    alice_headers = make_session_headers(test_settings, alice)
    bob_headers = make_session_headers(test_settings, bob)

    s1 = await client.post(
        "/api/v1/subscriptions",
        json={"url": "https://s1.example.com/rss.xml", "category": "Tech"},
        headers=alice_headers,
    )
    s2 = await client.post(
        "/api/v1/subscriptions",
        json={"url": "https://s2.example.com/rss.xml"},
        headers=alice_headers,
    )
    sb = await client.post(
        "/api/v1/subscriptions",
        json={"url": "https://sb.example.com/rss.xml", "category": "News"},
        headers=bob_headers,
    )

    f1_id = UUID(s1.json()["feed_id"])
    f2_id = UUID(s2.json()["feed_id"])
    fb_id = UUID(sb.json()["feed_id"])

    now = datetime.now(UTC)
    e1 = Entry(
        feed_id=f1_id, guid="1", title="T1", content_html="", content_text="1", published_at=now
    )
    e2 = Entry(
        feed_id=f1_id,
        guid="2",
        title="T2",
        content_html="",
        content_text="2",
        published_at=now - timedelta(minutes=1),
    )
    e3 = Entry(
        feed_id=f2_id, guid="3", title="U1", content_html="", content_text="3", published_at=now
    )
    eb = Entry(
        feed_id=fb_id, guid="b1", title="B1", content_html="", content_text="b", published_at=now
    )
    db_session.add_all([e1, e2, e3, eb])
    await db_session.commit()
    await db_session.refresh(e1)

    # Mark e1 read + starred for Alice
    state = await client.patch(
        f"/api/v1/entries/{e1.id}/state",
        json={"is_read": True, "is_starred": True},
        headers=alice_headers,
    )
    assert state.status_code == 200

    alice_stats = (await client.get("/api/v1/entries/stats", headers=alice_headers)).json()
    assert alice_stats["total_unread"] == 2
    assert alice_stats["total_starred"] == 1
    assert alice_stats["unread_by_feed"][str(f1_id)] == 1
    assert alice_stats["unread_by_feed"][str(f2_id)] == 1
    assert str(fb_id) not in alice_stats["unread_by_feed"]
    assert alice_stats["unread_by_category"] == {"Tech": 1, "Uncategorized": 1}

    bob_stats = (await client.get("/api/v1/entries/stats", headers=bob_headers)).json()
    assert bob_stats["total_unread"] == 1
    assert bob_stats["total_starred"] == 0
    assert bob_stats["unread_by_feed"] == {str(fb_id): 1}

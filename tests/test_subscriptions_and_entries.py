"""Tests for shared feeds, user isolation, cursor pagination, FTS5 search, and entry states."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import make_session_headers
from ulakrss.config import Settings
from ulakrss.db.models import Entry, Feed, User


async def test_health_endpoint(client: httpx.AsyncClient) -> None:
    resp = await client.get("/api/v1/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["version"] == "0.3.0-alpha"
    assert data["database_dialect"] == "sqlite"


async def test_shared_feed_deduplication_and_ssrf_rejection(
    client: httpx.AsyncClient,
    test_settings: Settings,
    db_session: AsyncSession,
    alice: User,
    bob: User,
) -> None:
    alice_headers = make_session_headers(test_settings, alice)
    bob_headers = make_session_headers(test_settings, bob)

    # SSRF target is rejected
    bad = await client.post(
        "/api/v1/subscriptions",
        json={"url": "http://169.254.169.254/latest/meta-data/"},
        headers=alice_headers,
    )
    assert bad.status_code == 400

    # Alice and Bob subscribe to the same feed URL -> shared Feed row
    url = "https://world.example.com/rss.xml"
    r1 = await client.post(
        "/api/v1/subscriptions",
        json={"url": url, "category": "Geopolitics", "custom_title": "World News"},
        headers=alice_headers,
    )
    assert r1.status_code == 201

    r2 = await client.post(
        "/api/v1/subscriptions",
        json={"url": url, "category": "News"},
        headers=bob_headers,
    )
    assert r2.status_code == 201
    assert r1.json()["feed_id"] == r2.json()["feed_id"]

    feed_count = (await db_session.execute(select(func.count(Feed.id)))).scalar_one()
    assert feed_count == 1

    # Duplicate subscription for same user returns 409
    dup = await client.post(
        "/api/v1/subscriptions",
        json={"url": url},
        headers=alice_headers,
    )
    assert dup.status_code == 409

    # Bob cannot modify or delete Alice's subscription
    alice_sub_id = r1.json()["id"]
    assert (
        await client.patch(
            f"/api/v1/subscriptions/{alice_sub_id}",
            json={"category": "Hacked"},
            headers=bob_headers,
        )
    ).status_code == 404
    assert (
        await client.delete(
            f"/api/v1/subscriptions/{alice_sub_id}",
            headers=bob_headers,
        )
    ).status_code == 404


async def test_entries_cursor_pagination_fts5_search_and_user_isolation(
    client: httpx.AsyncClient,
    test_settings: Settings,
    db_session: AsyncSession,
    alice: User,
    bob: User,
) -> None:
    alice_headers = make_session_headers(test_settings, alice)
    bob_headers = make_session_headers(test_settings, bob)

    # Alice subscribes to Feed A, Bob subscribes to Feed B
    sub_a = await client.post(
        "/api/v1/subscriptions",
        json={"url": "https://tech.example.com/rss.xml", "category": "Tech"},
        headers=alice_headers,
    )
    assert sub_a.status_code == 201
    feed_a_id = sub_a.json()["feed_id"]

    sub_b = await client.post(
        "/api/v1/subscriptions",
        json={"url": "https://finance.example.com/rss.xml", "category": "Finance"},
        headers=bob_headers,
    )
    assert sub_b.status_code == 201
    feed_b_id = sub_b.json()["feed_id"]

    # Insert 5 entries in Feed A and 1 entry in Feed B
    base_time = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    feed_a = (
        await db_session.execute(select(Feed).where(Feed.url == "https://tech.example.com/rss.xml"))
    ).scalar_one()
    feed_b = (
        await db_session.execute(
            select(Feed).where(Feed.url == "https://finance.example.com/rss.xml")
        )
    ).scalar_one()

    entries_a = [
        Entry(
            feed_id=feed_a.id,
            guid=f"guid-{i}",
            title=f"Article {i}: {'Quantum Computing' if i == 2 else 'General Tech'}",
            url=f"https://tech.example.com/posts/{i}",
            author="Jane Doe",
            content_html=f"<p>Body {i}</p>",
            content_text=f"Body {i} about {'superconducting qubits' if i == 2 else 'software'}",
            published_at=base_time + timedelta(hours=i),
        )
        for i in range(5)
    ]
    entry_b = Entry(
        feed_id=feed_b.id,
        guid="bob-guid-1",
        title="Quantum Computing in Finance",
        url="https://finance.example.com/posts/1",
        author="John Smith",
        content_html="<p>Secret finance brief</p>",
        content_text="Secret finance brief on qubits",
        published_at=base_time + timedelta(hours=10),
    )
    db_session.add_all([*entries_a, entry_b])
    await db_session.commit()

    # 1. Cursor pagination across Alice's 5 entries (limit=2 -> 3 pages)
    collected_ids: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        params: dict[str, object] = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        page = await client.get("/api/v1/entries", params=params, headers=alice_headers)
        assert page.status_code == 200
        payload = page.json()
        pages += 1
        collected_ids.extend(item["id"] for item in payload["items"])
        if not payload["has_more"]:
            assert payload["next_cursor"] is None
            break
        cursor = payload["next_cursor"]
        assert cursor is not None

    assert pages == 3
    assert len(collected_ids) == 5
    assert len(set(collected_ids)) == 5
    assert str(entry_b.id) not in collected_ids

    # 2. SQLite FTS5 search scoped strictly to Alice's subscriptions (even with punctuation)
    search_resp = await client.get(
        "/api/v1/entries",
        params={"q": "quantum: qubits!"},
        headers=alice_headers,
    )
    assert search_resp.status_code == 200
    search_items = search_resp.json()["items"]
    assert len(search_items) == 1
    assert search_items[0]["guid"] == "guid-2"
    assert search_items[0]["feed_id"] == feed_a_id

    # Bob searching "quantum" only gets Feed B's entry
    bob_search = await client.get(
        "/api/v1/entries",
        params={"q": "quantum"},
        headers=bob_headers,
    )
    assert bob_search.status_code == 200
    bob_items = bob_search.json()["items"]
    assert len(bob_items) == 1
    assert bob_items[0]["feed_id"] == feed_b_id

    # 3. Read/star state updates and isolation
    target_id = search_items[0]["id"]
    state_resp = await client.patch(
        f"/api/v1/entries/{target_id}/state",
        json={"is_read": True, "is_starred": True},
        headers=alice_headers,
    )
    assert state_resp.status_code == 200
    assert state_resp.json()["is_read"] is True
    assert state_resp.json()["is_starred"] is True

    # Bob cannot read or mutate Alice's unsubscribed entry
    bob_get = await client.get(f"/api/v1/entries/{target_id}", headers=bob_headers)
    assert bob_get.status_code == 404
    bob_patch = await client.patch(
        f"/api/v1/entries/{target_id}/state",
        json={"is_read": True},
        headers=bob_headers,
    )
    assert bob_patch.status_code == 404

    # Filter unread_only and starred_only for Alice
    unread = await client.get(
        "/api/v1/entries",
        params={"unread_only": True},
        headers=alice_headers,
    )
    assert len(unread.json()["items"]) == 4

    starred = await client.get(
        "/api/v1/entries",
        params={"starred_only": True},
        headers=alice_headers,
    )
    assert len(starred.json()["items"]) == 1
    assert starred.json()["items"][0]["id"] == target_id

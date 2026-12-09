"""Tests for admin feed-health & worker diagnostics endpoints and backoff reset."""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import make_session_headers
from ulakrss.config import Settings
from ulakrss.db.models import (
    Dashboard,
    DashboardSnapshot,
    Entry,
    EntryArchive,
    Feed,
    Subscription,
    User,
    utcnow,
)


@pytest.mark.asyncio
async def test_admin_diagnostics_access_control_and_metrics(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    alice: User,
    bob: User,
    test_settings: Settings,
) -> None:
    now = utcnow()
    # Promote alice to main_admin; bob stays standard user.
    alice.role = "main_admin"
    db_session.add(alice)

    healthy_feed = Feed(
        url="https://healthy.example.com/rss.xml",
        title="Healthy Feed",
        failure_count=0,
        last_fetched_at=now - timedelta(minutes=5),
        next_fetch_at=now + timedelta(minutes=10),
    )
    failing_feed = Feed(
        url="https://broken.example.com/rss.xml",
        title="Broken Feed",
        failure_count=4,
        last_fetched_at=now - timedelta(hours=2),
        next_fetch_at=now + timedelta(hours=3),
    )
    due_feed = Feed(
        url="https://due.example.com/rss.xml",
        title="Due Feed",
        failure_count=0,
        last_fetched_at=None,
        next_fetch_at=now - timedelta(minutes=1),
    )
    db_session.add_all([healthy_feed, failing_feed, due_feed])
    await db_session.flush()

    db_session.add_all(
        [
            Subscription(user_id=alice.id, feed_id=healthy_feed.id),
            Subscription(user_id=bob.id, feed_id=healthy_feed.id),
            Subscription(user_id=alice.id, feed_id=failing_feed.id),
        ]
    )

    e1 = Entry(
        feed_id=healthy_feed.id,
        guid="g1",
        title="Entry 1",
        content_html="<p>1</p>",
        content_text="1",
    )
    e2 = Entry(
        feed_id=healthy_feed.id,
        guid="g2",
        title="Entry 2",
        content_html="<p>2</p>",
        content_text="2",
    )
    dash = Dashboard(user_id=alice.id, title="Daily", prompt="Summarize")
    db_session.add_all([e1, e2, dash])
    await db_session.flush()

    db_session.add_all(
        [
            DashboardSnapshot(
                dashboard_id=dash.id,
                period_start=now - timedelta(days=1),
                period_end=now,
                status="pending",
            ),
            DashboardSnapshot(
                dashboard_id=dash.id,
                period_start=now - timedelta(days=2),
                period_end=now - timedelta(days=1),
                status="completed",
            ),
            DashboardSnapshot(
                dashboard_id=dash.id,
                period_start=now - timedelta(days=3),
                period_end=now - timedelta(days=2),
                status="failed",
            ),
            EntryArchive(entry_id=e1.id, format="pdf", status="completed"),
            EntryArchive(entry_id=e2.id, format="pdf", status="failed"),
        ]
    )
    await db_session.commit()

    # Standard user cannot access diagnostics or reset backoff
    bob_headers = make_session_headers(test_settings, bob)
    forbidden = await client.get("/api/v1/admin/diagnostics", headers=bob_headers)
    assert forbidden.status_code == 403
    forbidden_reset = await client.post(
        f"/api/v1/admin/feeds/{failing_feed.id}/reset-backoff",
        headers=bob_headers,
    )
    assert forbidden_reset.status_code == 403

    # Admin receives accurate counts with failing feed surfaced first
    alice_headers = make_session_headers(test_settings, alice)
    resp = await client.get("/api/v1/admin/diagnostics", headers=alice_headers)
    assert resp.status_code == 200
    payload = resp.json()

    assert payload["database_dialect"] == "sqlite"
    assert payload["total_users"] == 2
    assert payload["total_feeds"] == 3
    assert payload["total_entries"] == 2
    assert payload["failing_feeds_count"] == 1
    assert payload["due_feeds_count"] == 1
    assert payload["snapshots"] == {"pending": 1, "generating": 0, "completed": 1, "failed": 1}
    assert payload["archives"] == {"pending": 0, "generating": 0, "completed": 1, "failed": 1}

    feeds = payload["feeds"]
    assert len(feeds) == 3
    assert feeds[0]["id"] == str(failing_feed.id)
    assert feeds[0]["failure_count"] == 4
    assert feeds[0]["subscriber_count"] == 1
    assert feeds[1]["id"] == str(due_feed.id)
    assert feeds[1]["is_due"] is True
    assert feeds[2]["id"] == str(healthy_feed.id)
    assert feeds[2]["subscriber_count"] == 2
    assert feeds[2]["entry_count"] == 2

    # Delegated admin can also reset backoff on failing feed
    bob.role = "admin"
    db_session.add(bob)
    await db_session.commit()

    reset_resp = await client.post(
        f"/api/v1/admin/feeds/{failing_feed.id}/reset-backoff",
        headers=bob_headers,
    )
    assert reset_resp.status_code == 200
    reset_data = reset_resp.json()
    assert reset_data["failure_count"] == 0
    assert reset_data["is_due"] is True

    # Unknown feed returns 404
    missing = await client.post(
        f"/api/v1/admin/feeds/{uuid4()}/reset-backoff",
        headers=alice_headers,
    )
    assert missing.status_code == 404

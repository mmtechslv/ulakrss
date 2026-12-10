"""Tests for dashboard refresh deduplication, action queue listing, and mid-run cancellation."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import make_session_headers
from ulakrss.config import Settings
from ulakrss.core.security import SecretBox
from ulakrss.db.models import (
    Dashboard,
    DashboardSnapshot,
    Entry,
    EntryArchive,
    Feed,
    Subscription,
    User,
    UserAIConfig,
)
from ulakrss.schemas.ai import DashboardDigest
from ulakrss.services.ai.dashboards import generate_snapshot
from ulakrss.services.ai.llm import ResolvedLLMConfig
from ulakrss.services.archive.service import enqueue_entry_archive


class _SlowDigestLLMClient:
    def __init__(self) -> None:
        self.calls = 0

    async def generate_digest(
        self,
        config: ResolvedLLMConfig,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[DashboardDigest, dict[str, int]]:
        del config, system_prompt, user_prompt
        self.calls += 1
        return DashboardDigest(headline="Late result"), {"total_tokens": 10}

    async def stream_chat(
        self,
        config: ResolvedLLMConfig,
        *,
        messages: list[dict[str, str]],
    ) -> AsyncIterator[str]:
        del config, messages
        yield ""

    async def test_connection(self, config: ResolvedLLMConfig) -> tuple[bool, int, str | None]:
        del config
        return True, 1, None


@pytest.mark.asyncio
async def test_refresh_deduplicates_active_snapshot_and_cancels_mid_run(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    alice: User,
    bob: User,
) -> None:
    alice_headers = make_session_headers(test_settings, alice)
    bob_headers = make_session_headers(test_settings, bob)

    box = SecretBox.from_settings(test_settings)
    db_session.add(
        UserAIConfig(
            user_id=alice.id,
            provider="openai",
            model_name="gpt-4.1-mini",
            encrypted_api_key=box.encrypt_secret("sk-test-key"),
        )
    )
    dash = Dashboard(
        user_id=alice.id,
        title="Security Watch",
        prompt="Summarize CVEs",
        timeframe_days=7,
    )
    db_session.add(dash)
    await db_session.commit()
    await db_session.refresh(dash)

    # First refresh queues a pending snapshot.
    r1 = await client.post(f"/api/v1/dashboards/{dash.id}/refresh", headers=alice_headers)
    assert r1.status_code == 202
    snap_id = r1.json()["snapshot_id"]
    snap_uuid = UUID(snap_id)

    # Second refresh while pending returns the exact same snapshot_id.
    r2 = await client.post(f"/api/v1/dashboards/{dash.id}/refresh", headers=alice_headers)
    assert r2.status_code == 202
    assert r2.json()["snapshot_id"] == snap_id

    # Bob cannot cancel Alice's snapshot.
    r_bob = await client.post(
        f"/api/v1/queue/dashboard_digest/{snap_id}/cancel",
        headers=bob_headers,
    )
    assert r_bob.status_code == 404

    # Simulate worker claiming the snapshot mid-run, then Alice cancelling it.
    claim_tok = uuid4()
    snap = await db_session.get(DashboardSnapshot, snap_uuid)
    assert snap is not None
    snap.status = "generating"
    snap.claim_token = claim_tok
    await db_session.commit()

    r_cancel = await client.post(
        f"/api/v1/queue/dashboard_digest/{snap_id}/cancel",
        headers=alice_headers,
    )
    assert r_cancel.status_code == 200
    assert r_cancel.json()["status"] == "cancelled"
    assert r_cancel.json()["cancellable"] is False

    # Worker continues with stale claim_token: generate_snapshot must skip/preserve cancelled.
    await db_session.refresh(snap)
    llm = _SlowDigestLLMClient()
    result = await generate_snapshot(
        db_session,
        snap,
        settings=test_settings,
        llm_client=llm,
        claim_token=claim_tok,
    )
    assert result.status == "cancelled"
    assert llm.calls == 0

    # Completed snapshot returns 409 Conflict on cancel.
    completed = DashboardSnapshot(
        dashboard_id=dash.id,
        period_start=datetime.now(UTC) - timedelta(days=7),
        period_end=datetime.now(UTC),
        trigger_type="on_demand",
        status="completed",
    )
    db_session.add(completed)
    await db_session.commit()
    await db_session.refresh(completed)

    r_done = await client.post(f"/api/v1/snapshots/{completed.id}/cancel", headers=alice_headers)
    assert r_done.status_code == 409


@pytest.mark.asyncio
async def test_queue_lists_digests_and_archives_and_allows_requeue_after_cancel(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    alice: User,
) -> None:
    alice_headers = make_session_headers(test_settings, alice)

    feed = Feed(url="https://example.com/rss.xml", title="Example Feed")
    db_session.add(feed)
    await db_session.flush()
    db_session.add(Subscription(user_id=alice.id, feed_id=feed.id))
    entry = Entry(
        feed_id=feed.id,
        guid="entry-1",
        title="Kernel Patch Notes",
        url="https://example.com/post-1",
        content_html="<p>Body</p>",
        content_text="Body",
        published_at=datetime.now(UTC),
    )
    db_session.add(entry)
    dash = Dashboard(
        user_id=alice.id,
        title="Daily Brief",
        prompt="Summarize",
        timeframe_days=7,
    )
    db_session.add(dash)
    await db_session.flush()

    snap = DashboardSnapshot(
        dashboard_id=dash.id,
        period_start=datetime.now(UTC) - timedelta(days=7),
        period_end=datetime.now(UTC),
        trigger_type="on_demand",
        status="pending",
    )
    arch = EntryArchive(
        entry_id=entry.id,
        format="pdf",
        storage_backend="filesystem",
        status="generating",
        claim_token=uuid4(),
    )
    db_session.add_all([snap, arch])
    await db_session.commit()

    q_resp = await client.get("/api/v1/queue", headers=alice_headers)
    assert q_resp.status_code == 200
    data = q_resp.json()
    assert data["active_count"] == 2
    assert len(data["items"]) == 2
    # Generating item is sorted before pending item.
    assert data["items"][0]["kind"] == "pdf_archive"
    assert data["items"][0]["status"] == "generating"
    assert data["items"][0]["cancellable"] is True

    # Cancel PDF archive mid-run.
    c_resp = await client.post(
        f"/api/v1/queue/pdf_archive/{arch.id}/cancel",
        headers=alice_headers,
    )
    assert c_resp.status_code == 200
    assert c_resp.json()["status"] == "cancelled"

    # Re-enqueuing a cancelled archive resets it to pending.
    await db_session.refresh(arch)
    requeued = await enqueue_entry_archive(db_session, entry.id, settings=test_settings)
    assert requeued.id == arch.id
    assert requeued.status == "pending"

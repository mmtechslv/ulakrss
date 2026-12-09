"""PostgreSQL 16 integration tests (gated on POSTGRES_TEST_URL).

Verifies full SQLite/PostgreSQL parity per docs/SPEC.md Section 3:
- asyncpg engine & Alembic upgrade/downgrade migrations
- Native PostgreSQL JSONB columns via JSONBVariant
- PostgresSearch (tsvector + GIN index) ranking & strict multi-user isolation
- Concurrent worker job claiming with SELECT ... FOR UPDATE SKIP LOCKED
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.api.v1.auth import _issue_mobile_token_pair, mobile_logout, mobile_refresh_token
from ulakrss.config import Settings
from ulakrss.db.models import (
    Dashboard,
    DashboardSnapshot,
    Entry,
    EntryArchive,
    Feed,
    RefreshToken,
    Subscription,
    User,
    UserAPIToken,
)
from ulakrss.db.session import DatabaseManager
from ulakrss.repositories.jobs import (
    claim_due_feeds,
    claim_feed_for_manual_refresh,
    claim_pending_archives,
    claim_pending_snapshots,
)
from ulakrss.repositories.search import PostgresSearch, get_search_repository
from ulakrss.schemas.auth import MobileRefreshRequest
from ulakrss.services.ai.dashboards import enqueue_due_scheduled_dashboards

POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_URL", "").strip()
REPO_ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set POSTGRES_TEST_URL=postgresql+asyncpg://... to run PostgreSQL integration tests.",
)


def _run_alembic(connection: object, action: str, target: str) -> None:
    alembic_cfg = Config(str(REPO_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    alembic_cfg.attributes["connection"] = connection
    if action == "upgrade":
        command.upgrade(alembic_cfg, target)
    else:
        command.downgrade(alembic_cfg, target)


@pytest.fixture()
async def pg_db() -> AsyncIterator[DatabaseManager]:
    """Reset the test PostgreSQL schema cleanly via Alembic for every test."""
    settings = Settings(database_url=POSTGRES_TEST_URL)
    manager = DatabaseManager(settings)
    async with manager.engine.begin() as conn:
        await conn.run_sync(_run_alembic, "downgrade", "base")
        await conn.run_sync(_run_alembic, "upgrade", "head")
    try:
        yield manager
    finally:
        await manager.dispose()


async def test_postgres_alembic_jsonb_and_gin_index(pg_db: DatabaseManager) -> None:
    """Verify JSONBVariant creates real JSONB columns and 0001 creates ix_entries_fts_gin."""
    async with pg_db.session_factory() as session:
        # 1. Confirm GIN index for full-text search exists
        gin_idx = (
            await session.execute(
                text(
                    "SELECT indexdef FROM pg_indexes "
                    "WHERE tablename = 'entries' AND indexname = 'ix_entries_fts_gin'"
                )
            )
        ).scalar_one_or_none()
        assert gin_idx is not None
        assert "USING gin" in gin_idx.lower() or "using gin" in gin_idx.lower()

        # 2. Insert rows using JSONBVariant columns and verify native pg_typeof == 'jsonb'
        user = User(
            oidc_issuer="https://idp.example.com",
            oidc_sub="pg-user-1",
            email="pg@example.com",
            display_name="PG User",
        )
        session.add(user)
        await session.flush()

        token = UserAPIToken(
            user_id=user.id,
            name="PG Token",
            token_hash="a" * 64,
            scopes=["feeds:read", "mcp"],
        )
        session.add(token)
        await session.commit()

        pg_type = (
            await session.execute(
                text("SELECT pg_typeof(scopes)::text FROM user_api_tokens WHERE id = :id"),
                {"id": token.id},
            )
        ).scalar_one()
        assert pg_type == "jsonb"


async def test_postgres_search_tsvector_and_user_isolation(pg_db: DatabaseManager) -> None:
    """Verify PostgresSearch uses tsvector ranking and scopes results strictly by subscription."""
    async with pg_db.session_factory() as session:
        repo = get_search_repository(session)
        assert isinstance(repo, PostgresSearch)

        alice = User(oidc_issuer="https://idp.example.com", oidc_sub="pg-alice", email="a@ex.com")
        bob = User(oidc_issuer="https://idp.example.com", oidc_sub="pg-bob", email="b@ex.com")
        feed_a = Feed(url="https://pg-tech.example.com/rss.xml", title="PG Tech")
        feed_b = Feed(url="https://pg-fin.example.com/rss.xml", title="PG Finance")
        session.add_all([alice, bob, feed_a, feed_b])
        await session.flush()

        session.add_all(
            [
                Subscription(user_id=alice.id, feed_id=feed_a.id, category="Tech"),
                Subscription(user_id=bob.id, feed_id=feed_b.id, category="Finance"),
            ]
        )

        now = datetime.now(UTC)
        entry_a1 = Entry(
            feed_id=feed_a.id,
            guid="pg-a1",
            title="Kubernetes Helm Deployment Guide",
            content_html="<p>Kubernetes PostgreSQL guide</p>",
            content_text="Deploying UlakRSS on Kubernetes with PostgreSQL and Helm.",
            published_at=now - timedelta(hours=2),
        )
        entry_a2 = Entry(
            feed_id=feed_a.id,
            guid="pg-a2",
            title="Gardening Tips",
            content_html="<p>Tomatoes</p>",
            content_text="How to water tomatoes in summer.",
            published_at=now - timedelta(hours=1),
        )
        entry_b1 = Entry(
            feed_id=feed_b.id,
            guid="pg-b1",
            title="Bob Secret Kubernetes Memo",
            content_html="<p>Secret</p>",
            content_text="Private Kubernetes PostgreSQL architecture notes.",
            published_at=now,
        )
        session.add_all([entry_a1, entry_a2, entry_b1])
        await session.commit()

        alice_hits = await repo.search_entry_ids(
            session,
            user_id=alice.id,
            query="Kubernetes PostgreSQL",
            limit=10,
        )
        assert alice_hits == [entry_a1.id]

        bob_hits = await repo.search_entry_ids(
            session,
            user_id=bob.id,
            query="Kubernetes",
            limit=10,
        )
        assert bob_hits == [entry_b1.id]


async def test_postgres_skip_locked_concurrent_claiming(pg_db: DatabaseManager) -> None:
    """Verify FOR UPDATE SKIP LOCKED lets concurrent workers claim disjoint jobs."""
    now = datetime.now(UTC)

    async with pg_db.session_factory() as seed_session:
        user = User(oidc_issuer="https://idp.example.com", oidc_sub="pg-lock-user")
        feed_1 = Feed(
            url="https://lock1.example.com/rss.xml",
            next_fetch_at=now - timedelta(minutes=10),
        )
        feed_2 = Feed(
            url="https://lock2.example.com/rss.xml",
            next_fetch_at=now - timedelta(minutes=5),
        )
        seed_session.add_all([user, feed_1, feed_2])
        await seed_session.flush()

        dash = Dashboard(user_id=user.id, title="Lock Dash", prompt="Summarize")
        seed_session.add(dash)
        await seed_session.flush()

        snap_1 = DashboardSnapshot(
            dashboard_id=dash.id,
            period_start=now - timedelta(days=7),
            period_end=now,
            status="pending",
            created_at=now - timedelta(minutes=2),
        )
        snap_2 = DashboardSnapshot(
            dashboard_id=dash.id,
            period_start=now - timedelta(days=7),
            period_end=now,
            status="pending",
            created_at=now - timedelta(minutes=1),
        )

        entry_1 = Entry(
            feed_id=feed_1.id,
            guid="e1",
            title="E1",
            content_html="",
            content_text="e1",
            published_at=now,
        )
        entry_2 = Entry(
            feed_id=feed_2.id,
            guid="e2",
            title="E2",
            content_html="",
            content_text="e2",
            published_at=now,
        )
        seed_session.add_all([snap_1, snap_2, entry_1, entry_2])
        await seed_session.flush()

        arch_1 = EntryArchive(
            entry_id=entry_1.id,
            format="pdf",
            status="pending",
            created_at=now - timedelta(minutes=2),
        )
        arch_2 = EntryArchive(
            entry_id=entry_2.id,
            format="pdf",
            status="pending",
            created_at=now - timedelta(minutes=1),
        )
        seed_session.add_all([arch_1, arch_2])
        await seed_session.commit()

    # Hold a row-level FOR UPDATE lock on feed_1, snap_1, arch_1 in Session A;
    # Session B calling claim_* with limit=1 must skip locked rows and claim #2 immediately.
    async with (
        pg_db.session_factory() as session_a,
        pg_db.session_factory() as session_b,
    ):
        locked_feed = (
            await session_a.execute(
                select(Feed).where(Feed.id == feed_1.id).with_for_update()
            )
        ).scalar_one()
        locked_snap = (
            await session_a.execute(
                select(DashboardSnapshot)
                .where(DashboardSnapshot.id == snap_1.id)
                .with_for_update()
            )
        ).scalar_one()
        locked_arch = (
            await session_a.execute(
                select(EntryArchive).where(EntryArchive.id == arch_1.id).with_for_update()
            )
        ).scalar_one()
        assert locked_feed.id == feed_1.id
        assert locked_snap.id == snap_1.id
        assert locked_arch.id == arch_1.id

        claimed_feeds = await claim_due_feeds(session_b, limit=1, now=now)
        claimed_snaps = await claim_pending_snapshots(session_b, limit=1)
        claimed_archs = await claim_pending_archives(session_b, limit=1)

        assert [f.id for f in claimed_feeds] == [feed_2.id]
        assert [s.id for s in claimed_snaps] == [snap_2.id]
        assert [a.id for a in claimed_archs] == [arch_2.id]

        # Confirm Session A still cleanly rolls back without deadlock
        await session_a.rollback()


async def test_postgres_session_factory_handles_asyncpg_driver(pg_db: DatabaseManager) -> None:
    """Sanity-check active dialect & asyncpg driver."""
    session: AsyncSession
    async with pg_db.session_factory() as session:
        assert session.get_bind().dialect.name == "postgresql"
        assert session.get_bind().dialect.driver == "asyncpg"


async def _call_refresh(
    pg_db: DatabaseManager,
    settings: Settings,
    raw_token: str,
) -> tuple[str, str | None]:
    async with pg_db.session_factory() as session:
        req = SimpleNamespace(
            client=SimpleNamespace(host="127.0.0.1"),
            headers={},
            app=SimpleNamespace(state=SimpleNamespace()),
        )
        try:
            pair = await mobile_refresh_token(
                MobileRefreshRequest(refresh_token=raw_token),
                req,  # type: ignore[arg-type]
                session=session,
                settings=settings,
            )
            return ("ok", pair.refresh_token)
        except HTTPException as exc:
            return (f"err:{exc.status_code}", None)


async def test_postgres_mobile_refresh_rotation_atomic_and_concurrent_logout(
    pg_db: DatabaseManager,
) -> None:
    """Verify at most one concurrent refresh succeeds and concurrent logout leaves no live token."""
    settings = Settings(
        database_url=POSTGRES_TEST_URL,
        encryption_key=SecretStr(Fernet.generate_key().decode()),
        auth_rate_limit_max_attempts=100,
    )

    async with pg_db.session_factory() as seed_session:
        user = User(oidc_issuer="https://idp.example.com", oidc_sub="pg-refresh-user")
        seed_session.add(user)
        await seed_session.flush()
        pair_1, row_1 = await _issue_mobile_token_pair(
            seed_session, user=user, settings=settings
        )
        family_1 = row_1.family_id
        pair_2, row_2 = await _issue_mobile_token_pair(
            seed_session, user=user, settings=settings
        )
        family_2 = row_2.family_id
        await seed_session.commit()

    # 1. Two concurrent refreshes on the exact same refresh token -> at most 1 succeeds.
    r1, r2 = await asyncio.gather(
        _call_refresh(pg_db, settings, pair_1.refresh_token),
        _call_refresh(pg_db, settings, pair_1.refresh_token),
    )
    outcomes = sorted([r1[0], r2[0]])
    assert outcomes == ["err:401", "ok"]

    # Wait: the second concurrent refresh saw existing.revoked_at is not None after acquiring
    # the family lock and revoked the entire family cleanly, leaving 0 active tokens!
    async with pg_db.session_factory() as check_session:
        active_1 = list(
            (
                await check_session.execute(
                    select(RefreshToken).where(
                        RefreshToken.family_id == family_1,
                        RefreshToken.revoked_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert active_1 == []

    # 2. Concurrent refresh + logout on the same token family -> 0 active tokens remain either way!
    async def _call_logout(raw_token: str) -> str:
        async with pg_db.session_factory() as session:
            await mobile_logout(MobileRefreshRequest(refresh_token=raw_token), session=session)
            return "logged_out"

    res_refresh, res_logout = await asyncio.gather(
        _call_refresh(pg_db, settings, pair_2.refresh_token),
        _call_logout(pair_2.refresh_token),
    )
    assert res_logout == "logged_out"
    assert res_refresh[0] in {"ok", "err:401"}

    async with pg_db.session_factory() as check_session:
        active_2 = list(
            (
                await check_session.execute(
                    select(RefreshToken).where(
                        RefreshToken.family_id == family_2,
                        RefreshToken.revoked_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert active_2 == []


async def test_postgres_concurrent_manual_refresh_and_scheduled_dedup(
    pg_db: DatabaseManager,
) -> None:
    """Verify PostgreSQL shared-feed claim lock and unique scheduled snapshot deduplication."""
    now = datetime.now(UTC).replace(minute=10, second=0, microsecond=0)

    async with pg_db.session_factory() as seed_session:
        user = User(oidc_issuer="https://idp.example.com", oidc_sub="pg-rel-user")
        feed = Feed(
            url="https://pg-shared-refresh.example.com/rss.xml",
            next_fetch_at=now - timedelta(minutes=5),
        )
        seed_session.add_all([user, feed])
        await seed_session.flush()

        dash = Dashboard(
            user_id=user.id,
            title="HourlyPG",
            prompt="Summarize",
            auto_schedule_enabled=True,
            schedule_cron="0 * * * *",
            created_at=now - timedelta(hours=3),
        )
        seed_session.add(dash)
        await seed_session.commit()
        feed_id = feed.id
        dash_id = dash.id

    # 1. Concurrent manual refresh claims on the same shared feed -> strictly 1 succeeds.
    async def _claim_manual() -> str:
        async with pg_db.session_factory() as s:
            claimed, skip_status, _ = await claim_feed_for_manual_refresh(s, feed_id, now=now)
            return "claimed" if claimed is not None else (skip_status or "error")

    m1, m2 = await asyncio.gather(_claim_manual(), _claim_manual())
    assert sorted([m1, m2]) == ["claimed", "in_progress"]

    # Worker claim_due_feeds must also respect the active manual fetch lock.
    async with pg_db.session_factory() as worker_session:
        due = await claim_due_feeds(worker_session, limit=10, now=now)
        assert [f.id for f in due if f.id == feed_id] == []

    # 2. Concurrent scheduled dashboard runs for the same cron tick -> strictly 1 row created.
    async def _run_sched(run_at: datetime) -> int:
        async with pg_db.session_factory() as s:
            created = await enqueue_due_scheduled_dashboards(s, now=run_at)
            return len(created)

    c1, c2 = await asyncio.gather(_run_sched(now), _run_sched(now))
    assert c1 + c2 == 1

    async with pg_db.session_factory() as verify_session:
        snaps = list(
            (
                await verify_session.execute(
                    select(DashboardSnapshot).where(DashboardSnapshot.dashboard_id == dash_id)
                )
            )
            .scalars()
            .all()
        )
        assert len(snaps) == 1

    # Advancing 1 hour to the next cron tick creates a 2nd scheduled snapshot.
    c3 = await _run_sched(now + timedelta(hours=1))
    assert c3 == 1

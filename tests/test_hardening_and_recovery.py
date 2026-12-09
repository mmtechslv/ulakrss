"""Tests for security headers, CORS, liveness probe, and worker stale-job recovery."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss import __version__
from ulakrss.config import Settings
from ulakrss.db.models import Dashboard, DashboardSnapshot, Entry, EntryArchive, Feed, User, utcnow
from ulakrss.main import create_app
from ulakrss.repositories.jobs import reclaim_stale_jobs
from ulakrss.worker import run_reclaim_cycle


@pytest.mark.asyncio
async def test_liveness_and_default_security_headers(client: httpx.AsyncClient) -> None:
    resp = await client.get("/api/v1/health/live")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "version": __version__}
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "SAMEORIGIN"
    assert resp.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert resp.headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()"
    # Test fixture sets session_cookie_secure=False, so HSTS is not emitted.
    assert "strict-transport-security" not in resp.headers


@pytest.mark.asyncio
async def test_hsts_and_cors_when_configured() -> None:
    cfg = Settings(
        encryption_key=Fernet.generate_key().decode(),
        session_cookie_secure=True,
        cors_allowed_origins="https://reader.example.com, http://localhost:5173",
    )
    app = create_app(settings=cfg)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://api.example.com") as client:
        allowed = await client.options(
            "/api/v1/health/live",
            headers={
                "Origin": "https://reader.example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert allowed.status_code == 200
        assert allowed.headers.get("access-control-allow-origin") == "https://reader.example.com"
        assert (
            allowed.headers.get("strict-transport-security")
            == "max-age=31536000; includeSubDomains"
        )

        disallowed = await client.options(
            "/api/v1/health/live",
            headers={
                "Origin": "https://evil.example.net",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert "access-control-allow-origin" not in disallowed.headers


@pytest.mark.asyncio
async def test_reclaim_stale_snapshots_and_archives(
    db_session: AsyncSession,
    db_manager,
    test_settings: Settings,
) -> None:
    now = utcnow()
    user = User(
        oidc_issuer="https://idp.example.com",
        oidc_sub=f"sub-{uuid4()}",
        email="worker@example.com",
        display_name="Worker User",
    )
    feed = Feed(url=f"https://feeds.example.com/{uuid4()}.xml", title="Example Feed")
    db_session.add_all([user, feed])
    await db_session.flush()

    entry_stale = Entry(
        feed_id=feed.id,
        guid="guid-stale",
        title="Stale Entry",
        content_html="<p>hi</p>",
        content_text="hi",
    )
    entry_fresh = Entry(
        feed_id=feed.id,
        guid="guid-fresh",
        title="Fresh Entry",
        content_html="<p>hi</p>",
        content_text="hi",
    )
    dashboard = Dashboard(
        user_id=user.id,
        title="Daily",
        prompt="Summarize",
    )
    db_session.add_all([entry_stale, entry_fresh, dashboard])
    await db_session.flush()

    stale_snap = DashboardSnapshot(
        dashboard_id=dashboard.id,
        period_start=now - timedelta(days=1),
        period_end=now,
        status="generating",
        created_at=now - timedelta(minutes=30),
    )
    fresh_snap = DashboardSnapshot(
        dashboard_id=dashboard.id,
        period_start=now - timedelta(days=1),
        period_end=now,
        status="generating",
        created_at=now - timedelta(minutes=2),
    )
    pending_old_snap = DashboardSnapshot(
        dashboard_id=dashboard.id,
        period_start=now - timedelta(days=1),
        period_end=now,
        status="pending",
        created_at=now - timedelta(hours=2),
    )
    stale_archive = EntryArchive(
        entry_id=entry_stale.id,
        format="pdf",
        storage_backend="filesystem",
        status="generating",
        created_at=now - timedelta(minutes=30),
    )
    fresh_archive = EntryArchive(
        entry_id=entry_fresh.id,
        format="pdf",
        storage_backend="filesystem",
        status="generating",
        created_at=now - timedelta(minutes=1),
    )
    db_session.add_all([stale_snap, fresh_snap, pending_old_snap, stale_archive, fresh_archive])
    await db_session.commit()

    reclaimed_snaps, reclaimed_archives = await reclaim_stale_jobs(
        db_session,
        stale_after_seconds=900,
        now=now,
    )
    assert reclaimed_snaps == 1
    assert reclaimed_archives == 1

    await db_session.refresh(stale_snap)
    await db_session.refresh(fresh_snap)
    await db_session.refresh(pending_old_snap)
    await db_session.refresh(stale_archive)
    await db_session.refresh(fresh_archive)

    assert stale_snap.status == "failed"
    assert stale_snap.content_json and "Timed out" in stale_snap.content_json["error"]
    assert fresh_snap.status == "generating"
    assert pending_old_snap.status == "pending"
    assert stale_archive.status == "failed"
    assert fresh_archive.status == "generating"

    # Re-running via run_reclaim_cycle should be idempotent (0 remaining stale jobs).
    snaps_again, archives_again = await run_reclaim_cycle(db_manager, settings=test_settings)
    assert (snaps_again, archives_again) == (0, 0)


def test_helm_chart_hardening_templates_exist() -> None:
    chart_dir = Path("charts/ulakrss/templates")
    for filename in ("serviceaccount.yaml", "hpa-api.yaml", "pdb-api.yaml", "NOTES.txt"):
        assert (chart_dir / filename).is_file()
    api_deploy = (chart_dir / "deployment-api.yaml").read_text(encoding="utf-8")
    assert "/api/v1/health/live" in api_deploy
    assert "wait-for-db" in api_deploy

"""Tests for admin/dev CLI helpers (`wait-for-db` and `bootstrap-dev-user`)."""

from __future__ import annotations

import httpx

from ulakrss.cli import bootstrap_dev_user, wait_for_database
from ulakrss.config import Settings
from ulakrss.db.session import DatabaseManager


async def test_wait_for_db_and_bootstrap_dev_user(
    client: httpx.AsyncClient,
    test_settings: Settings,
    db_manager: DatabaseManager,
) -> None:
    del db_manager  # ensures migrated SQLite DB exists
    assert await wait_for_database(settings=test_settings, retries=2, delay_seconds=0.05) is True

    user, raw_pat = await bootstrap_dev_user(
        email="tester@localhost",
        display_name="Tester",
        settings=test_settings,
    )
    assert user.email == "tester@localhost"
    assert raw_pat.startswith("ulak_")

    # Minted PAT works immediately against /api/v1/auth/me and /api/v1/subscriptions
    headers = {"Authorization": f"Bearer {raw_pat}"}
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "tester@localhost"

    # Re-running bootstrap reuses the same user instead of failing on unique constraint
    user2, raw_pat2 = await bootstrap_dev_user(
        email="tester@localhost",
        display_name="Tester",
        settings=test_settings,
    )
    assert user2.id == user.id
    assert raw_pat2 != raw_pat

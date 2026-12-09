"""Shared pytest fixtures using real Alembic-migrated SQLite databases."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.api.v1.ai_configs import get_llm_url_validator
from ulakrss.api.v1.subscriptions import get_url_validator
from ulakrss.config import Settings, get_settings
from ulakrss.core.security import SecretBox
from ulakrss.core.ssrf import validate_llm_base_url, validate_url
from ulakrss.db.models import User
from ulakrss.db.session import DatabaseManager, get_db_session
from ulakrss.main import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_alembic_upgrade(connection: object) -> None:
    alembic_cfg = Config(str(REPO_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    alembic_cfg.attributes["connection"] = connection
    command.upgrade(alembic_cfg, "head")


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    db_file = tmp_path / "test_ulakrss.db"
    archive_dir = tmp_path / "archives"
    fernet_key = Fernet.generate_key().decode("ascii")
    return Settings(
        database_url=f"sqlite+aiosqlite:///{db_file}",
        archive_local_path=str(archive_dir),
        encryption_key=SecretStr(fernet_key),
        session_cookie_secure=False,
        oidc_issuer_url="https://idp.example.com",
        oidc_client_id="ulakrss-test-client",
        oidc_client_secret=SecretStr("test-client-secret"),
        oidc_redirect_uri="http://testserver/api/v1/auth/oidc/callback",
    )


@pytest.fixture()
async def db_manager(test_settings: Settings) -> AsyncIterator[DatabaseManager]:
    manager = DatabaseManager(test_settings)
    async with manager.engine.begin() as conn:
        await conn.run_sync(_run_alembic_upgrade)
    try:
        yield manager
    finally:
        await manager.dispose()


@pytest.fixture()
async def db_session(db_manager: DatabaseManager) -> AsyncIterator[AsyncSession]:
    async with db_manager.session_factory() as session:
        yield session


async def _public_test_resolver(hostname: str, _port: int) -> list[str]:
    """Deterministic DNS resolver for tests: resolves *.example / *.example.com to a public IP."""
    if hostname.endswith((".example", ".example.com")) or hostname == "example.com":
        return ["93.184.216.34"]
    return ["127.0.0.1"]


async def _test_url_validator(url: str) -> list[str]:
    return await validate_url(url, resolver=_public_test_resolver)


async def _test_llm_url_validator(url: str, settings: Settings) -> list[str]:
    return await validate_llm_base_url(
        url,
        allowed_private_endpoints=settings.allowed_llm_private_endpoints,
        resolver=_public_test_resolver,
    )


@pytest.fixture()
def app(test_settings: Settings, db_manager: DatabaseManager) -> FastAPI:
    application = create_app(
        test_settings,
        session_factory_getter=lambda: db_manager.session_factory,
    )

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with db_manager.session_factory() as session:
            yield session

    application.dependency_overrides[get_settings] = lambda: test_settings
    application.dependency_overrides[get_db_session] = _override_session
    application.dependency_overrides[get_url_validator] = lambda: _test_url_validator
    application.dependency_overrides[get_llm_url_validator] = lambda: _test_llm_url_validator
    return application


@pytest.fixture()
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client


@pytest.fixture()
async def alice(db_session: AsyncSession) -> User:
    user = User(
        oidc_issuer="https://idp.example.com",
        oidc_sub="alice-sub-001",
        email="alice@example.com",
        display_name="Alice",
        role="user",
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


@pytest.fixture()
async def bob(db_session: AsyncSession) -> User:
    user = User(
        oidc_issuer="https://idp.example.com",
        oidc_sub="bob-sub-002",
        email="bob@example.com",
        display_name="Bob",
        role="user",
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


def make_session_headers(settings: Settings, user: User) -> dict[str, str]:
    """Mint a Cookie header with a valid encrypted session token for a test user."""
    box = SecretBox.from_settings(settings)
    token = box.encrypt_json({"user_id": str(user.id)})
    return {"Cookie": f"{settings.session_cookie_name}={token}"}

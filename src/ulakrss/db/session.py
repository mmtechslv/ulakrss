"""Async SQLAlchemy engine & session management for SQLite and PostgreSQL."""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from ulakrss.config import Settings, get_settings


def _ensure_sqlite_parent_dir(database_url: str) -> None:
    """Ensure the directory for a file-based SQLite database exists."""
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite":
        return
    db_path = url.database
    if db_path and db_path != ":memory:":
        Path(db_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)


def create_engine_from_url(database_url: str, *, echo: bool = False) -> AsyncEngine:
    """Create a dialect-configured async engine for SQLite or PostgreSQL."""
    _ensure_sqlite_parent_dir(database_url)
    url = make_url(database_url)
    is_sqlite = url.get_backend_name() == "sqlite"

    engine_kwargs: dict[str, Any] = {
        "echo": echo,
        "pool_pre_ping": not is_sqlite,
    }
    if is_sqlite:
        engine_kwargs["connect_args"] = {"check_same_thread": False}

    engine = create_async_engine(database_url, **engine_kwargs)

    if is_sqlite:

        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA busy_timeout=5000")
                cursor.execute("PRAGMA journal_mode=WAL")
            finally:
                cursor.close()

    return engine


class DatabaseManager:
    """Holds the application's async engine and sessionmaker."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self.engine: AsyncEngine = create_engine_from_url(
            self._settings.database_url,
            echo=self._settings.db_echo,
        )
        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )

    async def dispose(self) -> None:
        await self.engine.dispose()

    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.session_factory() as session:
            yield session


_db_manager: DatabaseManager | None = None


def get_db_manager() -> DatabaseManager:
    global _db_manager
    if _db_manager is None:
        _db_manager = DatabaseManager()
    return _db_manager


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding an async database session."""
    manager = get_db_manager()
    async with manager.session_factory() as session:
        yield session

"""Async Alembic environment configured for SQLite (batch) & PostgreSQL parity."""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from ulakrss.config import get_settings
from ulakrss.db.models import Base
from ulakrss.db.session import _ensure_sqlite_parent_dir

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def get_database_url() -> str:
    configured = config.get_main_option("sqlalchemy.url")
    # Allow explicit override (e.g. from test harness) while defaulting to Settings.
    if config.attributes.get("database_url"):
        return str(config.attributes["database_url"])
    settings = get_settings()
    return settings.database_url or configured or "sqlite+aiosqlite:///./data/ulakrss.db"


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = get_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


_PG_MIGRATION_ADVISORY_LOCK_ID = 7321948102


def do_run_migrations(connection: Connection) -> None:
    is_pg = connection.dialect.name == "postgresql"
    if is_pg:
        # Serialize concurrent Alembic initContainers across multi-replica pods.
        connection.execute(text(f"SELECT pg_advisory_lock({_PG_MIGRATION_ADVISORY_LOCK_ID})"))
        connection.commit()
    try:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()
    finally:
        if is_pg:
            connection.execute(text(f"SELECT pg_advisory_unlock({_PG_MIGRATION_ADVISORY_LOCK_ID})"))
            connection.commit()


async def run_async_migrations() -> None:
    """Run migrations against an async SQLAlchemy engine."""
    url = get_database_url()
    _ensure_sqlite_parent_dir(url)
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = url

    connectable = async_engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    connectable = config.attributes.get("connection")
    if connectable is not None:
        do_run_migrations(connectable)
        return
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

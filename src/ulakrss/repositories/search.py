"""Full-text search abstraction across SQLite (FTS5) and PostgreSQL (tsvector + GIN)."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_FTS5_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def _format_fts5_query(raw_query: str) -> str:
    """Convert raw user search text into a safe FTS5 MATCH expression."""
    tokens = _FTS5_TOKEN_RE.findall(raw_query)
    if not tokens:
        return ""
    return " AND ".join(f'"{token}"*' for token in tokens)


class SearchRepository(ABC):
    """Dialect-agnostic full-text search interface over a user's subscribed entries."""

    @abstractmethod
    async def search_entry_ids(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        query: str,
        feed_id: UUID | None = None,
        limit: int = 50,
    ) -> list[UUID]:
        """Return matching entry UUIDs ordered by relevance and recency."""


class SQLiteSearch(SearchRepository):
    """SQLite FTS5 implementation backed by the `entries_fts` virtual table."""

    async def search_entry_ids(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        query: str,
        feed_id: UUID | None = None,
        limit: int = 50,
    ) -> list[UUID]:
        fts_query = _format_fts5_query(query)
        if not fts_query:
            return []

        params: dict[str, object] = {
            "fts_query": fts_query,
            "user_id": user_id.hex,
            "limit": limit,
        }
        feed_clause = ""
        if feed_id is not None:
            feed_clause = "AND e.feed_id = :feed_id"
            params["feed_id"] = feed_id.hex

        sql = text(
            f"""
            SELECT e.id
            FROM entries_fts fts
            JOIN entries e ON e.id = fts.entry_id
            JOIN subscriptions s ON s.feed_id = e.feed_id
            WHERE entries_fts MATCH :fts_query
              AND s.user_id = :user_id
              {feed_clause}
            ORDER BY bm25(entries_fts), e.published_at DESC
            LIMIT :limit
            """
        )
        result = await session.execute(sql, params)
        rows = result.scalars().all()
        return [row if isinstance(row, UUID) else UUID(str(row)) for row in rows]


class PostgresSearch(SearchRepository):
    """PostgreSQL tsvector + GIN implementation."""

    async def search_entry_ids(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        query: str,
        feed_id: UUID | None = None,
        limit: int = 50,
    ) -> list[UUID]:
        cleaned = query.strip()
        if not cleaned:
            return []

        params: dict[str, object] = {
            "query": cleaned,
            "user_id": user_id,
            "limit": limit,
        }
        feed_clause = ""
        if feed_id is not None:
            feed_clause = "AND e.feed_id = :feed_id"
            params["feed_id"] = feed_id

        sql = text(
            f"""
            SELECT e.id
            FROM entries e
            JOIN subscriptions s ON s.feed_id = e.feed_id
            WHERE s.user_id = :user_id
              {feed_clause}
              AND to_tsvector(
                    'simple',
                    coalesce(e.title, '') || ' ' ||
                    coalesce(e.content_text, '') || ' ' ||
                    coalesce(e.author, '')
                  ) @@ plainto_tsquery('simple', :query)
            ORDER BY ts_rank_cd(
                to_tsvector(
                    'simple',
                    coalesce(e.title, '') || ' ' ||
                    coalesce(e.content_text, '') || ' ' ||
                    coalesce(e.author, '')
                ),
                plainto_tsquery('simple', :query)
            ) DESC, e.published_at DESC
            LIMIT :limit
            """
        )
        result = await session.execute(sql, params)
        rows = result.scalars().all()
        return [row if isinstance(row, UUID) else UUID(str(row)) for row in rows]


def get_search_repository(session: AsyncSession) -> SearchRepository:
    """Return the SearchRepository matching the active SQLAlchemy dialect."""
    dialect_name = session.get_bind().dialect.name
    if dialect_name == "postgresql":
        return PostgresSearch()
    return SQLiteSearch()

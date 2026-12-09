"""Interactive Agent Chat retrieval (FTS + recency) and streaming synthesis."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.db.models import Entry, Subscription, utcnow
from ulakrss.repositories.search import get_search_repository
from ulakrss.schemas.ai import ChatMessage
from ulakrss.services.ai.prompts import CHAT_SYSTEM_PROMPT, format_untrusted_articles


async def retrieve_chat_context_entries(
    session: AsyncSession,
    *,
    user_id: UUID,
    query: str,
    feed_ids: list[UUID] | None = None,
    timeframe_days: int = 14,
    limit: int = 15,
) -> list[Entry]:
    """Retrieve relevant subscribed entries via FTS, backfilled with recent entries."""
    cutoff = utcnow() - timedelta(days=timeframe_days)
    search_repo = get_search_repository(session)

    matched_ids: list[UUID] = []
    if feed_ids and len(feed_ids) == 1:
        matched_ids = await search_repo.search_entry_ids(
            session,
            user_id=user_id,
            query=query,
            feed_id=feed_ids[0],
            limit=limit,
        )
    else:
        matched_ids = await search_repo.search_entry_ids(
            session,
            user_id=user_id,
            query=query,
            limit=limit * 2,
        )

    entries: list[Entry] = []
    seen_ids: set[UUID] = set()

    if matched_ids:
        stmt = (
            select(Entry)
            .join(
                Subscription,
                and_(
                    Subscription.feed_id == Entry.feed_id,
                    Subscription.user_id == user_id,
                ),
            )
            .where(Entry.id.in_(matched_ids), Entry.published_at >= cutoff)
        )
        if feed_ids:
            stmt = stmt.where(Entry.feed_id.in_(feed_ids))

        rows = (await session.execute(stmt)).scalars().all()
        by_id = {entry.id: entry for entry in rows}
        for eid in matched_ids:
            if eid in by_id and eid not in seen_ids:
                entries.append(by_id[eid])
                seen_ids.add(eid)
                if len(entries) >= limit:
                    return entries

    # Supplement with recent subscribed articles if FTS returned fewer than limit.
    remaining = limit - len(entries)
    if remaining > 0:
        recent_stmt = (
            select(Entry)
            .join(
                Subscription,
                and_(
                    Subscription.feed_id == Entry.feed_id,
                    Subscription.user_id == user_id,
                ),
            )
            .where(Entry.published_at >= cutoff)
        )
        if feed_ids:
            recent_stmt = recent_stmt.where(Entry.feed_id.in_(feed_ids))
        if seen_ids:
            recent_stmt = recent_stmt.where(Entry.id.not_in(seen_ids))

        recent_stmt = recent_stmt.order_by(Entry.published_at.desc()).limit(remaining)
        for entry in (await session.execute(recent_stmt)).scalars().all():
            entries.append(entry)

    return entries


def build_chat_messages(
    *,
    user_message: str,
    history: list[ChatMessage],
    context_entries: list[Entry],
) -> list[dict[str, str]]:
    """Assemble hardened chat messages with untrusted article XML delimiters."""
    articles_xml = format_untrusted_articles(context_entries)
    system_content = (
        f"{CHAT_SYSTEM_PROMPT}\n\n"
        f"Available Articles ({len(context_entries)}):\n{articles_xml}"
    )
    messages: list[dict[str, str]] = [{"role": "system", "content": system_content}]
    for item in history:
        messages.append({"role": item.role, "content": item.content})
    messages.append({"role": "user", "content": user_message})
    return messages

"""Interactive Agent Chat retrieval (query normalization, OR-BM25 FTS, tags, time-bucketing)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.db.models import Entry, Subscription, UserEntryState, utcnow
from ulakrss.repositories.search import get_search_repository
from ulakrss.schemas.ai import ChatMessage
from ulakrss.services.ai.prompts import CHAT_SYSTEM_PROMPT, format_untrusted_articles

_WORD_RE = re.compile(r"\w+", re.UNICODE)
_DAYS_RE = re.compile(r"\b(?:last|past)\s+(\d{1,3})\s+days?\b", re.IGNORECASE)
_WEEKS_RE = re.compile(r"\b(?:last|past)\s+(\d{1,2})\s+weeks?\b", re.IGNORECASE)
_MONTHS_RE = re.compile(r"\b(?:last|past)\s+(\d{1,2})\s+months?\b", re.IGNORECASE)
_LAST_MONTH_RE = re.compile(r"\b(?:last|past|this)\s+month\b", re.IGNORECASE)
_LAST_WEEK_RE = re.compile(r"\b(?:last|past|this)\s+week\b", re.IGNORECASE)

_CHAT_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "about",
        "across",
        "after",
        "all",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "article",
        "articles",
        "be",
        "been",
        "biggest",
        "brief",
        "briefing",
        "by",
        "can",
        "could",
        "day",
        "days",
        "did",
        "digest",
        "do",
        "does",
        "explain",
        "feed",
        "feeds",
        "for",
        "from",
        "give",
        "happen",
        "happened",
        "happening",
        "has",
        "have",
        "headline",
        "headlines",
        "how",
        "in",
        "into",
        "is",
        "it",
        "key",
        "last",
        "latest",
        "list",
        "major",
        "me",
        "month",
        "months",
        "more",
        "most",
        "my",
        "news",
        "of",
        "on",
        "or",
        "overview",
        "past",
        "please",
        "post",
        "posts",
        "recent",
        "recently",
        "recap",
        "recurring",
        "report",
        "show",
        "some",
        "stories",
        "story",
        "subscribed",
        "subscriptions",
        "summarize",
        "summary",
        "tell",
        "that",
        "the",
        "their",
        "themes",
        "there",
        "these",
        "this",
        "those",
        "to",
        "today",
        "top",
        "update",
        "updates",
        "was",
        "week",
        "weeks",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "with",
        "would",
        "year",
        "years",
    }
)


@dataclass
class ChatRetrievalResult:
    """Retrieved entries and metadata for grounded Agent Chat synthesis."""

    entries: list[Entry]
    effective_tags_by_id: dict[UUID, list[str]] = field(default_factory=dict)
    effective_timeframe_days: int = 14
    retrieval_mode: Literal["topic_match", "tag_filter", "recent_fallback"] = "topic_match"
    query_keywords: list[str] = field(default_factory=list)


def extract_query_keywords(query: str, *, max_terms: int = 12) -> list[str]:
    """Extract informative non-stopword tokens from a natural-language chat question."""
    keywords: list[str] = []
    seen: set[str] = set()
    for raw in _WORD_RE.findall(query):
        token = raw.lower()
        if len(token) < 2 or token.isdigit() or token in _CHAT_STOPWORDS:
            continue
        if token not in seen:
            seen.add(token)
            keywords.append(token)
            if len(keywords) >= max_terms:
                break
    return keywords


def infer_timeframe_days(query: str, requested_days: int) -> int:
    """Widen timeframe when the user's question explicitly asks for a longer window."""
    inferred = 0
    if m := _DAYS_RE.search(query):
        inferred = max(inferred, int(m.group(1)))
    if m := _WEEKS_RE.search(query):
        inferred = max(inferred, int(m.group(1)) * 7)
    if m := _MONTHS_RE.search(query):
        inferred = max(inferred, int(m.group(1)) * 30)
    if _LAST_MONTH_RE.search(query):
        inferred = max(inferred, 30)
    if _LAST_WEEK_RE.search(query):
        inferred = max(inferred, 7)

    effective = max(requested_days, inferred)
    return min(90, max(1, effective))


def _normalize_tag_list(tags: list[str] | None) -> list[str]:
    if not tags:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        cleaned = raw.strip().lower().lstrip("#")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _effective_tags_for_entry(entry: Entry, state: UserEntryState | None) -> list[str]:
    raw = (
        state.ai_tags
        if state is not None and isinstance(state.ai_tags, list)
        else (entry.tags if isinstance(entry.tags, list) else [])
    )
    return [str(t).strip().lower() for t in raw if str(t).strip()]


def _select_chronologically_balanced(
    candidates: list[Entry],
    *,
    cutoff: datetime,
    now: datetime,
    limit: int,
    effective_days: int,
) -> list[Entry]:
    """Spread selected articles across weekly buckets on multi-week queries."""
    if len(candidates) <= limit or effective_days < 14:
        return candidates[:limit]

    total_seconds = max((now - cutoff).total_seconds(), 1.0)
    num_buckets = min(6, max(2, effective_days // 7))
    buckets: list[list[Entry]] = [[] for _ in range(num_buckets)]

    for entry in candidates:
        age_seconds = max(0.0, (now - entry.published_at).total_seconds())
        ratio = min(0.999999, age_seconds / total_seconds)
        bucket_idx = int(ratio * num_buckets)
        buckets[bucket_idx].append(entry)

    selected: list[Entry] = []
    seen_ids: set[UUID] = set()
    while len(selected) < limit:
        added_this_round = False
        for bucket in buckets:
            while bucket and bucket[0].id in seen_ids:
                bucket.pop(0)
            if bucket:
                item = bucket.pop(0)
                seen_ids.add(item.id)
                selected.append(item)
                added_this_round = True
                if len(selected) >= limit:
                    break
        if not added_this_round:
            break
    return selected


async def retrieve_chat_context(
    session: AsyncSession,
    *,
    user_id: UUID,
    query: str,
    feed_ids: list[UUID] | None = None,
    tags: list[str] | None = None,
    timeframe_days: int = 14,
    limit: int = 30,
) -> ChatRetrievalResult:
    """Retrieve subscribed entries via OR-BM25 FTS, tag matching, and chronological spreading."""
    now = utcnow()
    effective_days = infer_timeframe_days(query, timeframe_days)
    cutoff = now - timedelta(days=effective_days)
    keywords = extract_query_keywords(query)
    normalized_tag_filter = set(_normalize_tag_list(tags))
    search_repo = get_search_repository(session)

    # Load recent subscribed entries + per-user tag overrides within timeframe
    base_stmt = (
        select(Entry, UserEntryState)
        .join(
            Subscription,
            and_(
                Subscription.feed_id == Entry.feed_id,
                Subscription.user_id == user_id,
            ),
        )
        .outerjoin(
            UserEntryState,
            and_(
                UserEntryState.entry_id == Entry.id,
                UserEntryState.user_id == user_id,
            ),
        )
        .where(Entry.published_at >= cutoff)
    )
    if feed_ids:
        base_stmt = base_stmt.where(Entry.feed_id.in_(feed_ids))
    base_stmt = base_stmt.order_by(Entry.published_at.desc()).limit(300)

    recent_rows = list((await session.execute(base_stmt)).all())
    entries_by_id: dict[UUID, Entry] = {}
    tags_by_id: dict[UUID, list[str]] = {}
    ordered_recent: list[Entry] = []

    for entry, state in recent_rows:
        eff_tags = _effective_tags_for_entry(entry, state)
        if normalized_tag_filter and not (normalized_tag_filter & set(eff_tags)):
            continue
        entries_by_id[entry.id] = entry
        tags_by_id[entry.id] = eff_tags
        ordered_recent.append(entry)

    # Signal 1: OR-ranked FTS using stopword-stripped keywords
    fts_ranked_ids: list[UUID] = []
    if keywords:
        fts_query = " ".join(keywords)
        if feed_ids and len(feed_ids) == 1:
            fts_ranked_ids = await search_repo.search_entry_ids(
                session,
                user_id=user_id,
                query=fts_query,
                feed_id=feed_ids[0],
                limit=limit * 4,
                match_any=True,
            )
        else:
            fts_ranked_ids = await search_repo.search_entry_ids(
                session,
                user_id=user_id,
                query=fts_query,
                limit=limit * 4,
                match_any=True,
            )

    # Ensure any FTS-matched entries inside cutoff beyond top-300 recent are also hydrated
    missing_fts_ids = [eid for eid in fts_ranked_ids if eid not in entries_by_id]
    if missing_fts_ids:
        extra_stmt = (
            select(Entry, UserEntryState)
            .join(
                Subscription,
                and_(
                    Subscription.feed_id == Entry.feed_id,
                    Subscription.user_id == user_id,
                ),
            )
            .outerjoin(
                UserEntryState,
                and_(
                    UserEntryState.entry_id == Entry.id,
                    UserEntryState.user_id == user_id,
                ),
            )
            .where(Entry.id.in_(missing_fts_ids), Entry.published_at >= cutoff)
        )
        if feed_ids:
            extra_stmt = extra_stmt.where(Entry.feed_id.in_(feed_ids))
        for entry, state in (await session.execute(extra_stmt)).all():
            eff_tags = _effective_tags_for_entry(entry, state)
            if normalized_tag_filter and not (normalized_tag_filter & set(eff_tags)):
                continue
            entries_by_id[entry.id] = entry
            tags_by_id[entry.id] = eff_tags

    # Combine FTS hits + tag-keyword hits
    matched_candidates: list[Entry] = []
    seen_matched: set[UUID] = set()
    for eid in fts_ranked_ids:
        if eid in entries_by_id and eid not in seen_matched:
            matched_candidates.append(entries_by_id[eid])
            seen_matched.add(eid)

    if keywords:
        kw_set = set(keywords)
        for entry in ordered_recent:
            if entry.id in seen_matched:
                continue
            entry_tags = tags_by_id.get(entry.id, [])
            if any(kw in tag or tag in kw_set for tag in entry_tags for kw in kw_set):
                matched_candidates.append(entry)
                seen_matched.add(entry.id)

    if matched_candidates:
        selected = _select_chronologically_balanced(
            matched_candidates,
            cutoff=cutoff,
            now=now,
            limit=limit,
            effective_days=effective_days,
        )
        mode: Literal["topic_match", "tag_filter", "recent_fallback"] = (
            "tag_filter" if normalized_tag_filter else "topic_match"
        )
        return ChatRetrievalResult(
            entries=selected,
            effective_tags_by_id={e.id: tags_by_id.get(e.id, []) for e in selected},
            effective_timeframe_days=effective_days,
            retrieval_mode=mode,
            query_keywords=keywords,
        )

    if normalized_tag_filter:
        selected = _select_chronologically_balanced(
            ordered_recent,
            cutoff=cutoff,
            now=now,
            limit=limit,
            effective_days=effective_days,
        )
        return ChatRetrievalResult(
            entries=selected,
            effective_tags_by_id={e.id: tags_by_id.get(e.id, []) for e in selected},
            effective_timeframe_days=effective_days,
            retrieval_mode="tag_filter",
            query_keywords=keywords,
        )

    # Honest fallback: no topic matches found, supply recent subscribed articles
    selected = _select_chronologically_balanced(
        ordered_recent,
        cutoff=cutoff,
        now=now,
        limit=limit,
        effective_days=effective_days,
    )
    return ChatRetrievalResult(
        entries=selected,
        effective_tags_by_id={e.id: tags_by_id.get(e.id, []) for e in selected},
        effective_timeframe_days=effective_days,
        retrieval_mode="recent_fallback",
        query_keywords=keywords,
    )


async def retrieve_chat_context_entries(
    session: AsyncSession,
    *,
    user_id: UUID,
    query: str,
    feed_ids: list[UUID] | None = None,
    tags: list[str] | None = None,
    timeframe_days: int = 14,
    limit: int = 30,
) -> list[Entry]:
    """Backward-compatible wrapper returning retrieved Entry objects."""
    result = await retrieve_chat_context(
        session,
        user_id=user_id,
        query=query,
        feed_ids=feed_ids,
        tags=tags,
        timeframe_days=timeframe_days,
        limit=limit,
    )
    return result.entries


def build_chat_messages(
    *,
    user_message: str,
    history: list[ChatMessage],
    context_entries: list[Entry],
    effective_tags_by_id: dict[UUID, list[str]] | None = None,
    effective_timeframe_days: int | None = None,
    retrieval_mode: str | None = None,
) -> list[dict[str, str]]:
    """Assemble hardened chat messages with untrusted article XML delimiters."""
    max_per_entry = 1400 if len(context_entries) > 15 else 1800
    max_total = 48000 if len(context_entries) > 15 else 40000
    articles_xml = format_untrusted_articles(
        context_entries,
        entry_tags_by_id=effective_tags_by_id,
        max_chars_per_entry=max_per_entry,
        max_total_chars=max_total,
    )

    context_meta_parts: list[str] = [f"Available Articles ({len(context_entries)})"]
    if effective_timeframe_days is not None:
        context_meta_parts.append(f"Timeframe: last {effective_timeframe_days} days")
    if retrieval_mode == "recent_fallback":
        context_meta_parts.append(
            "Retrieval Note: No exact keyword/tag matches were found; these are recent "
            "subscribed articles. Clearly state if the requested topic is not covered."
        )
    header = " | ".join(context_meta_parts)

    system_content = f"{CHAT_SYSTEM_PROMPT}\n\n{header}:\n{articles_xml}"
    messages: list[dict[str, str]] = [{"role": "system", "content": system_content}]
    for item in history:
        messages.append({"role": item.role, "content": item.content})
    messages.append({"role": "user", "content": user_message})
    return messages

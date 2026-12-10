"""Tests for smart Agent Chat retrieval: OR-BM25, stopword stripping, tags, and time-bucketing."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import make_session_headers
from ulakrss.api.v1.chat import get_llm_client
from ulakrss.config import Settings
from ulakrss.core.security import SecretBox
from ulakrss.db.models import Entry, Feed, Subscription, User, UserAIConfig, UserEntryState, utcnow
from ulakrss.repositories.search import _format_fts5_query, _format_pg_or_tsquery
from ulakrss.services.ai.chat import (
    extract_query_keywords,
    infer_timeframe_days,
    retrieve_chat_context,
)
from ulakrss.services.ai.llm import ResolvedLLMConfig


class _CaptureChatLLM:
    """Fake LLM client that records the exact messages sent by /api/v1/chat/stream."""

    def __init__(self) -> None:
        self.last_messages: list[dict[str, str]] = []

    async def stream_chat(
        self,
        config: ResolvedLLMConfig,
        *,
        messages: list[dict[str, str]],
    ) -> AsyncIterator[str]:
        self.last_messages = messages
        yield "Synthesized answer."


def test_query_helpers_and_dual_db_or_formatters() -> None:
    kws = extract_query_keywords("Summarize the last 30 days of France politics news please!")
    assert kws == ["france", "politics"]
    assert infer_timeframe_days("Summarize the last 30 days of France politics", 14) == 30
    assert infer_timeframe_days("What happened in the past 2 weeks?", 7) == 14
    assert infer_timeframe_days("Latest updates", 30) == 30
    assert infer_timeframe_days("past 6 months overview", 14) == 90

    assert _format_fts5_query("france politics", match_any=True) == '"france"* OR "politics"*'
    assert _format_fts5_query("france politics", match_any=False) == '"france"* AND "politics"*'
    assert _format_pg_or_tsquery("france politics") == "france:* | politics:*"


@pytest.mark.asyncio
async def test_natural_language_30d_query_matches_topic_and_spreads_across_weeks(
    db_session: AsyncSession,
    alice: User,
) -> None:
    now = utcnow()
    feed = Feed(url="https://news.example.com/rss", title="World News", next_fetch_at=now)
    db_session.add(feed)
    await db_session.flush()
    db_session.add(Subscription(user_id=alice.id, feed_id=feed.id))

    # Add 16 France politics articles spread across 4 weeks (days 1..28)
    france_ids = set()
    for week_idx in range(4):
        for j in range(4):
            days_ago = week_idx * 7 + j + 1
            entry = Entry(
                feed_id=feed.id,
                guid=f"fr-{week_idx}-{j}",
                title=f"France parliament budget debate week {week_idx + 1} part {j}",
                content_html="<p>French politics update.</p>",
                content_text="France parliament politics debate over fiscal policy.",
                tags=["france", "politics"],
                published_at=now - timedelta(days=days_ago),
            )
            db_session.add(entry)
            await db_session.flush()
            france_ids.add(entry.id)

    # Add 10 unrelated very recent tech articles (today)
    for k in range(10):
        db_session.add(
            Entry(
                feed_id=feed.id,
                guid=f"tech-{k}",
                title=f"New GPU release {k}",
                content_html="<p>Hardware.</p>",
                content_text="Graphics card benchmark and silicon launch.",
                tags=["hardware", "gpu"],
                published_at=now - timedelta(hours=k + 1),
            )
        )
    await db_session.commit()

    # Even with default timeframe_days=14, natural-language "last 30 days" widens to 30
    res = await retrieve_chat_context(
        db_session,
        user_id=alice.id,
        query="Summarize the last 30 days of France politics news",
        timeframe_days=14,
        limit=8,
    )
    assert res.effective_timeframe_days == 30
    assert res.retrieval_mode == "topic_match"
    assert len(res.entries) == 8
    assert all(e.id in france_ids for e in res.entries)

    # Verify chronological bucket spreading covers both recent (<=7d) and older (>21d) weeks
    ages = [(now - e.published_at).days for e in res.entries]
    assert any(age <= 7 for age in ages)
    assert any(age >= 21 for age in ages)


@pytest.mark.asyncio
async def test_chat_stream_tag_filter_and_xml_tags_attribute(
    app: FastAPI,
    client: AsyncClient,
    db_session: AsyncSession,
    alice: User,
    test_settings: Settings,
) -> None:
    now = utcnow()
    box = SecretBox.from_settings(test_settings)
    db_session.add(
        UserAIConfig(
            user_id=alice.id,
            provider="openai",
            model_name="gpt-4o-mini",
            encrypted_api_key=box.encrypt_secret("sk-test-key"),
        )
    )
    feed = Feed(url="https://geo.example.com/rss", title="Geo Feed", next_fetch_at=now)
    db_session.add(feed)
    await db_session.flush()
    db_session.add(Subscription(user_id=alice.id, feed_id=feed.id))

    tagged_entry = Entry(
        feed_id=feed.id,
        guid="pol-1",
        title="Cabinet reshuffle announced",
        content_html="<p>Ministers appointed.</p>",
        content_text="Prime minister announced a new cabinet.",
        tags=["general"],
        published_at=now - timedelta(days=2),
    )
    other_entry = Entry(
        feed_id=feed.id,
        guid="sport-1",
        title="Championship match recap",
        content_html="<p>Goals scored.</p>",
        content_text="Football match ended 2-1.",
        tags=["sports"],
        published_at=now - timedelta(days=1),
    )
    db_session.add_all([tagged_entry, other_entry])
    await db_session.flush()
    # Per-user ai_tags override should also be honored by chat tag filtering
    db_session.add(
        UserEntryState(
            user_id=alice.id,
            entry_id=tagged_entry.id,
            is_read=False,
            is_starred=False,
            ai_tags=["politics", "cabinet"],
        )
    )
    await db_session.commit()

    fake_llm = _CaptureChatLLM()
    app.dependency_overrides[get_llm_client] = lambda: fake_llm
    try:
        resp = await client.post(
            "/api/v1/chat/stream",
            headers=make_session_headers(test_settings, alice),
            json={
                "message": "What happened recently?",
                "timeframe_days": 14,
                "tags": ["politics"],
            },
        )
        assert resp.status_code == 200
        body_text = resp.text
        sources_line = next(
            line for line in body_text.splitlines() if line.startswith("data: ")
        )
        sources_evt: dict[str, Any] = json.loads(sources_line.removeprefix("data: "))
        assert sources_evt["retrieval_mode"] == "tag_filter"
        assert sources_evt["effective_timeframe_days"] == 14
        assert len(sources_evt["sources"]) == 1
        assert sources_evt["sources"][0]["entry_id"] == str(tagged_entry.id)
        assert sources_evt["sources"][0]["tags"] == ["politics", "cabinet"]

        system_prompt = fake_llm.last_messages[0]["content"]
        assert 'tags="politics, cabinet"' in system_prompt
        assert "Championship match recap" not in system_prompt
    finally:
        app.dependency_overrides.pop(get_llm_client, None)

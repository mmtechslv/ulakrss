"""Smart Dashboard snapshot generation, BYOK config resolution, cron scheduling, and pruning."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from uuid import UUID

from croniter import croniter
from sqlalchemy import and_, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.config import Settings, get_settings
from ulakrss.core.security import SecretBox
from ulakrss.db.models import (
    Dashboard,
    DashboardSnapshot,
    Entry,
    Subscription,
    UserAIConfig,
    utcnow,
)
from ulakrss.schemas.ai import DashboardDigest, DigestCitation
from ulakrss.services.ai.llm import (
    LiteLLMClient,
    LLMClient,
    LLMServiceError,
    ResolvedLLMConfig,
    build_litellm_model,
)
from ulakrss.services.ai.prompts import DASHBOARD_SYSTEM_PROMPT, build_dashboard_user_prompt

logger = logging.getLogger(__name__)


class AIConfigMissingError(ValueError):
    """Raised when a user has not configured a BYOK AI provider."""


async def resolve_user_ai_config(
    session: AsyncSession,
    *,
    user_id: UUID,
    settings: Settings | None = None,
    ai_config_id: UUID | None = None,
) -> ResolvedLLMConfig:
    """Load and decrypt a user's BYOK AI configuration without logging secrets."""
    stmt = select(UserAIConfig).where(UserAIConfig.user_id == user_id)
    if ai_config_id is not None:
        stmt = stmt.where(UserAIConfig.id == ai_config_id)
    else:
        stmt = stmt.order_by(UserAIConfig.updated_at.desc()).limit(1)

    config = (await session.execute(stmt)).scalar_one_or_none()
    if config is None:
        raise AIConfigMissingError(
            "No AI provider configuration found. Configure a BYOK provider at /api/v1/ai-configs."
        )

    decrypted_key: str | None = None
    if config.encrypted_api_key:
        box = SecretBox.from_settings(settings or get_settings())
        decrypted_key = box.decrypt_secret(config.encrypted_api_key)

    return ResolvedLLMConfig(
        provider=config.provider,
        model_name=config.model_name,
        litellm_model=build_litellm_model(config.provider, config.model_name),
        base_url=config.base_url,
        api_key=decrypted_key,
    )


async def fetch_dashboard_entries(
    session: AsyncSession,
    dashboard: Dashboard,
    *,
    period_start: datetime,
    period_end: datetime,
    limit: int = 40,
) -> list[Entry]:
    """Fetch subscribed entries for a dashboard timeframe, strictly scoped to dashboard.user_id."""
    stmt = (
        select(Entry)
        .join(
            Subscription,
            and_(
                Subscription.feed_id == Entry.feed_id,
                Subscription.user_id == dashboard.user_id,
            ),
        )
        .where(
            Entry.published_at >= period_start,
            Entry.published_at <= period_end,
        )
    )

    if dashboard.feed_ids:
        feed_uuids = [UUID(str(fid)) for fid in dashboard.feed_ids]
        stmt = stmt.where(Entry.feed_id.in_(feed_uuids))

    stmt = stmt.order_by(Entry.published_at.desc()).limit(limit)
    return list((await session.execute(stmt)).scalars().all())


def _sanitize_digest_citations(digest: DashboardDigest, entries: list[Entry]) -> DashboardDigest:
    """Keep only citations that reference actual source entries fetched for this snapshot."""
    entry_map = {entry.id: entry for entry in entries}
    valid_ids = set(entry_map.keys())

    cleaned_sections = []
    referenced_ids: list[UUID] = []
    for section in digest.sections:
        filtered = [eid for eid in section.citation_entry_ids if eid in valid_ids]
        referenced_ids.extend(filtered)
        cleaned_sections.append(section.model_copy(update={"citation_entry_ids": filtered}))

    seen_citations: set[UUID] = set()
    cleaned_citations: list[DigestCitation] = []
    for citation in digest.citations:
        if citation.entry_id in valid_ids and citation.entry_id not in seen_citations:
            source = entry_map[citation.entry_id]
            seen_citations.add(citation.entry_id)
            cleaned_citations.append(
                DigestCitation(
                    entry_id=source.id,
                    title=source.title,
                    url=source.url,
                )
            )

    for eid in referenced_ids:
        if eid not in seen_citations:
            source = entry_map[eid]
            seen_citations.add(eid)
            cleaned_citations.append(
                DigestCitation(entry_id=source.id, title=source.title, url=source.url)
            )

    return digest.model_copy(
        update={"sections": cleaned_sections, "citations": cleaned_citations}
    )


async def prune_archived_snapshots(session: AsyncSession, dashboard: Dashboard) -> int:
    """Delete oldest completed snapshots exceeding dashboard.max_archived_snapshots."""
    max_keep = dashboard.max_archived_snapshots
    if max_keep is None or max_keep < 1:
        return 0

    stmt = (
        select(DashboardSnapshot.id)
        .where(
            DashboardSnapshot.dashboard_id == dashboard.id,
            DashboardSnapshot.status == "completed",
        )
        .order_by(DashboardSnapshot.created_at.desc())
    )
    all_ids = list((await session.execute(stmt)).scalars().all())
    stale_ids = all_ids[max_keep:]
    if not stale_ids:
        return 0

    await session.execute(delete(DashboardSnapshot).where(DashboardSnapshot.id.in_(stale_ids)))
    await session.commit()
    return len(stale_ids)


async def generate_snapshot(
    session: AsyncSession,
    snapshot: DashboardSnapshot,
    *,
    settings: Settings | None = None,
    llm_client: LLMClient | None = None,
) -> DashboardSnapshot:
    """Generate a single dashboard snapshot (invoked by the background worker)."""
    cfg = settings or get_settings()
    client = llm_client or LiteLLMClient(settings=cfg)

    dashboard = await session.get(Dashboard, snapshot.dashboard_id)
    if dashboard is None:
        snapshot.status = "failed"
        snapshot.content_json = {"error": "Dashboard no longer exists."}
        await session.commit()
        return snapshot

    snapshot.status = "generating"
    await session.commit()

    try:
        entries = await fetch_dashboard_entries(
            session,
            dashboard,
            period_start=snapshot.period_start,
            period_end=snapshot.period_end,
        )
        snapshot.source_entry_ids = [str(entry.id) for entry in entries]

        if not entries:
            empty_digest = DashboardDigest(
                headline=f"No new articles for '{dashboard.title}' in this period",
                sections=[],
                key_takeaways=[
                    "No matching articles were published within the selected timeframe."
                ],
                citations=[],
            )
            snapshot.content_json = empty_digest.model_dump(mode="json")
            snapshot.model_used = "none"
            snapshot.token_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            snapshot.status = "completed"
            await session.commit()
            await prune_archived_snapshots(session, dashboard)
            return snapshot

        resolved_ai = await resolve_user_ai_config(
            session,
            user_id=dashboard.user_id,
            settings=cfg,
        )
        user_prompt = build_dashboard_user_prompt(dashboard.title, dashboard.prompt, entries)
        digest, token_usage = await client.generate_digest(
            resolved_ai,
            system_prompt=DASHBOARD_SYSTEM_PROMPT,
            user_prompt=user_prompt,
        )
        sanitized_digest = _sanitize_digest_citations(digest, entries)

        snapshot.content_json = sanitized_digest.model_dump(mode="json")
        snapshot.model_used = resolved_ai.litellm_model
        snapshot.token_usage = token_usage
        snapshot.status = "completed"
        await session.commit()
        await prune_archived_snapshots(session, dashboard)
        return snapshot

    except (AIConfigMissingError, LLMServiceError, ValueError) as exc:
        snapshot.status = "failed"
        snapshot.content_json = {"error": str(exc)}
        await session.commit()
        logger.warning("Snapshot generation failed (snapshot=%s): %s", snapshot.id, exc)
        return snapshot
    except Exception as exc:
        snapshot.status = "failed"
        snapshot.content_json = {"error": f"Unexpected error: {type(exc).__name__}"}
        await session.commit()
        logger.exception("Unexpected error generating snapshot %s", snapshot.id)
        return snapshot


async def enqueue_dashboard_snapshot(
    session: AsyncSession,
    dashboard: Dashboard,
    *,
    trigger_type: str = "on_demand",
    now: datetime | None = None,
) -> DashboardSnapshot:
    """Create a pending DashboardSnapshot row for worker processing."""
    period_end = now or utcnow()
    period_start = period_end - timedelta(days=dashboard.timeframe_days)
    snapshot = DashboardSnapshot(
        dashboard_id=dashboard.id,
        period_start=period_start,
        period_end=period_end,
        trigger_type=trigger_type,
        status="pending",
        created_at=period_end,
    )
    session.add(snapshot)
    await session.commit()
    await session.refresh(snapshot)
    return snapshot


async def enqueue_due_scheduled_dashboards(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> list[DashboardSnapshot]:
    """Queue scheduled snapshots for opt-in cron dashboards whose last tick has not run yet."""
    current_time = now or utcnow()
    stmt = select(Dashboard).where(
        Dashboard.auto_schedule_enabled.is_(True),
        Dashboard.schedule_cron.is_not(None),
    )
    dashboards = list((await session.execute(stmt)).scalars().all())

    created: list[DashboardSnapshot] = []
    for dashboard in dashboards:
        if not dashboard.schedule_cron or not croniter.is_valid(dashboard.schedule_cron):
            continue

        last_due_tick = croniter(dashboard.schedule_cron, current_time).get_prev(datetime)
        if last_due_tick.tzinfo is None:
            last_due_tick = last_due_tick.replace(tzinfo=current_time.tzinfo)

        # Do not retroactively trigger for ticks before the dashboard existed.
        if last_due_tick < dashboard.created_at:
            continue

        existing_stmt = (
            select(DashboardSnapshot.id)
            .where(
                DashboardSnapshot.dashboard_id == dashboard.id,
                DashboardSnapshot.trigger_type == "scheduled",
                DashboardSnapshot.period_end >= last_due_tick,
            )
            .limit(1)
        )
        if (await session.execute(existing_stmt)).scalar_one_or_none() is not None:
            continue

        snapshot = await enqueue_dashboard_snapshot(
            session,
            dashboard,
            trigger_type="scheduled",
            now=current_time,
        )
        created.append(snapshot)

    return created

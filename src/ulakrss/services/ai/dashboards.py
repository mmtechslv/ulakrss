"""Smart Dashboard snapshot generation, BYOK config resolution, cron scheduling, and pruning."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from croniter import croniter
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.config import Settings, get_settings
from ulakrss.core.security import SecretBox
from ulakrss.db.models import (
    AIGroup,
    Dashboard,
    DashboardSnapshot,
    Entry,
    Subscription,
    User,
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
from ulakrss.services.tagging import is_user_ai_managed, resolve_global_ai_config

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
    """Load effective LLM config for either an admin-managed user or an independent BYOK user."""
    user = (
        await session.execute(
            select(User).where(User.id == user_id).execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if user is not None and is_user_ai_managed(user):
        group_cfg_id: UUID | None = None
        if user.ai_group_id is not None:
            group = await session.get(AIGroup, user.ai_group_id)
            if group is not None:
                group_cfg_id = group.ai_config_id

        resolved_global = await resolve_global_ai_config(
            session,
            config_id=group_cfg_id,
            settings=settings,
        )
        if resolved_global is None:
            raise AIConfigMissingError(
                "Your AI provider is managed by an administrator, "
                "but no global AI model is configured yet."
            )
        return resolved_global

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


async def _finalize_snapshot(
    session: AsyncSession,
    *,
    snapshot_id: UUID,
    expected_token: UUID | None,
    status: str,
    content_json: dict[str, Any] | None,
    source_entry_ids: list[str] | None = None,
    model_used: str | None = None,
    token_usage: dict[str, int] | None = None,
) -> bool:
    """Persist a snapshot result only if this caller still owns the active generating claim."""
    token_clause = (
        DashboardSnapshot.claim_token == expected_token
        if expected_token is not None
        else DashboardSnapshot.claim_token.is_(None)
    )
    values: dict[str, Any] = {
        "status": status,
        "content_json": content_json,
        "claim_token": None,
        "lease_expires_at": None,
    }
    if source_entry_ids is not None:
        values["source_entry_ids"] = source_entry_ids
    if model_used is not None:
        values["model_used"] = model_used
    if token_usage is not None:
        values["token_usage"] = token_usage

    res = await session.execute(
        update(DashboardSnapshot)
        .where(
            DashboardSnapshot.id == snapshot_id,
            DashboardSnapshot.status == "generating",
            token_clause,
        )
        .values(**values)
    )
    if res.rowcount != 1:
        logger.warning(
            "Expired or superseded claim for snapshot=%s; discarding late result.",
            snapshot_id,
        )
        return False

    await session.commit()
    return True


async def generate_snapshot(
    session: AsyncSession,
    snapshot: DashboardSnapshot,
    *,
    settings: Settings | None = None,
    llm_client: LLMClient | None = None,
    claim_token: UUID | None = None,
) -> DashboardSnapshot:
    """Generate a single dashboard snapshot while enforcing claim lease ownership."""
    cfg = settings or get_settings()
    client = llm_client or LiteLLMClient(settings=cfg)
    snapshot_id = snapshot.id
    snapshot_status = snapshot.status
    snapshot_period_start = snapshot.period_start
    snapshot_period_end = snapshot.period_end
    expected_token = claim_token if claim_token is not None else snapshot.claim_token

    dashboard = await session.get(Dashboard, snapshot.dashboard_id)
    if dashboard is None:
        await _finalize_snapshot(
            session,
            snapshot_id=snapshot_id,
            expected_token=expected_token,
            status="failed",
            content_json={"error": "Dashboard no longer exists."},
        )
        await session.refresh(snapshot)
        return snapshot

    if snapshot_status == "pending":
        snapshot.status = "generating"
        await session.commit()

    source_entry_ids: list[str] | None = None
    try:
        entries = await fetch_dashboard_entries(
            session,
            dashboard,
            period_start=snapshot_period_start,
            period_end=snapshot_period_end,
        )
        source_entry_ids = [str(entry.id) for entry in entries]

        if not entries:
            empty_digest = DashboardDigest(
                headline=f"No new articles for '{dashboard.title}' in this period",
                sections=[],
                key_takeaways=[
                    "No matching articles were published within the selected timeframe."
                ],
                citations=[],
            )
            owned = await _finalize_snapshot(
                session,
                snapshot_id=snapshot.id,
                expected_token=expected_token,
                status="completed",
                content_json=empty_digest.model_dump(mode="json"),
                source_entry_ids=source_entry_ids,
                model_used="none",
                token_usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            )
            await session.refresh(snapshot)
            if owned:
                await prune_archived_snapshots(session, dashboard)
            return snapshot

        current_status = (
            await session.execute(
                select(DashboardSnapshot.status).where(DashboardSnapshot.id == snapshot_id)
            )
        ).scalar_one_or_none()
        if current_status == "cancelled":
            await session.refresh(snapshot)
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

        owned = await _finalize_snapshot(
            session,
            snapshot_id=snapshot_id,
            expected_token=expected_token,
            status="completed",
            content_json=sanitized_digest.model_dump(mode="json"),
            source_entry_ids=source_entry_ids,
            model_used=resolved_ai.litellm_model,
            token_usage=token_usage,
        )
        await session.refresh(snapshot)
        if owned:
            await prune_archived_snapshots(session, dashboard)
        return snapshot

    except (AIConfigMissingError, LLMServiceError, ValueError) as exc:
        await _finalize_snapshot(
            session,
            snapshot_id=snapshot_id,
            expected_token=expected_token,
            status="failed",
            content_json={"error": str(exc)},
            source_entry_ids=source_entry_ids,
        )
        await session.refresh(snapshot)
        logger.warning("Snapshot generation failed (snapshot=%s): %s", snapshot_id, exc)
        return snapshot
    except Exception as exc:
        await _finalize_snapshot(
            session,
            snapshot_id=snapshot_id,
            expected_token=expected_token,
            status="failed",
            content_json={"error": f"Unexpected error: {type(exc).__name__}"},
            source_entry_ids=source_entry_ids,
        )
        await session.refresh(snapshot)
        logger.exception("Unexpected error generating snapshot %s", snapshot_id)
        return snapshot


async def enqueue_dashboard_snapshot(
    session: AsyncSession,
    dashboard: Dashboard,
    *,
    trigger_type: str = "on_demand",
    now: datetime | None = None,
    scheduled_for: datetime | None = None,
    commit: bool = True,
) -> DashboardSnapshot:
    """Create a pending DashboardSnapshot row for worker processing (deduped for on-demand)."""
    if trigger_type == "on_demand":
        active_stmt = (
            select(DashboardSnapshot)
            .where(
                DashboardSnapshot.dashboard_id == dashboard.id,
                DashboardSnapshot.status.in_(("pending", "generating")),
            )
            .order_by(DashboardSnapshot.created_at.desc())
            .limit(1)
        )
        existing_active = (await session.execute(active_stmt)).scalar_one_or_none()
        if existing_active is not None:
            return existing_active

    period_end = now or utcnow()
    period_start = period_end - timedelta(days=dashboard.timeframe_days)
    snapshot = DashboardSnapshot(
        dashboard_id=dashboard.id,
        period_start=period_start,
        period_end=period_end,
        scheduled_for=scheduled_for,
        trigger_type=trigger_type,
        status="pending",
        created_at=period_end,
    )
    session.add(snapshot)
    if commit:
        await session.commit()
        await session.refresh(snapshot)
    else:
        await session.flush()
    return snapshot


async def cancel_dashboard_snapshot(
    session: AsyncSession,
    *,
    snapshot_id: UUID,
    user_id: UUID,
) -> tuple[DashboardSnapshot | None, str]:
    """Cancel a pending or mid-run dashboard snapshot owned by user_id."""
    stmt = (
        select(DashboardSnapshot)
        .join(Dashboard, Dashboard.id == DashboardSnapshot.dashboard_id)
        .where(
            DashboardSnapshot.id == snapshot_id,
            Dashboard.user_id == user_id,
        )
    )
    snapshot = (await session.execute(stmt)).scalar_one_or_none()
    if snapshot is None:
        return None, "not_found"
    if snapshot.status in ("completed", "failed"):
        return snapshot, "already_terminal"
    if snapshot.status == "cancelled":
        return snapshot, "already_cancelled"

    snapshot.status = "cancelled"
    snapshot.claim_token = None
    snapshot.claimed_at = None
    snapshot.lease_expires_at = None
    snapshot.content_json = {"cancelled": True, "detail": "Cancelled by user."}
    await session.commit()
    await session.refresh(snapshot)
    return snapshot, "cancelled"


async def enqueue_due_scheduled_dashboards(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> list[DashboardSnapshot]:
    """Queue deduplicated scheduled snapshots keyed uniquely on (dashboard_id, scheduled_for)."""
    current_time = now or utcnow()
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=UTC)
    stmt = select(Dashboard).where(
        Dashboard.auto_schedule_enabled.is_(True),
        Dashboard.schedule_cron.is_(None).is_(False),
    )
    dashboards = list((await session.execute(stmt)).scalars().all())

    created: list[DashboardSnapshot] = []
    for dashboard in dashboards:
        if not dashboard.schedule_cron or not croniter.is_valid(dashboard.schedule_cron):
            continue

        last_due_tick = croniter(dashboard.schedule_cron, current_time).get_prev(datetime)
        if last_due_tick.tzinfo is None:
            last_due_tick = last_due_tick.replace(tzinfo=UTC)
        else:
            last_due_tick = last_due_tick.astimezone(UTC)

        # Do not retroactively trigger for ticks before the dashboard existed.
        if last_due_tick < dashboard.created_at:
            continue

        existing_stmt = (
            select(DashboardSnapshot.id)
            .where(
                DashboardSnapshot.dashboard_id == dashboard.id,
                DashboardSnapshot.trigger_type == "scheduled",
                or_(
                    DashboardSnapshot.scheduled_for == last_due_tick,
                    and_(
                        DashboardSnapshot.scheduled_for.is_(None),
                        DashboardSnapshot.period_end >= last_due_tick,
                    ),
                ),
            )
            .limit(1)
        )
        if (await session.execute(existing_stmt)).scalar_one_or_none() is not None:
            continue

        try:
            async with session.begin_nested():
                snapshot = await enqueue_dashboard_snapshot(
                    session,
                    dashboard,
                    trigger_type="scheduled",
                    now=current_time,
                    scheduled_for=last_due_tick,
                    commit=False,
                )
            created.append(snapshot)
        except IntegrityError:
            # Competing worker inserted the snapshot for this (dashboard_id, scheduled_for) tick.
            continue

    if created:
        await session.commit()
        for snap in created:
            await session.refresh(snap)

    return created

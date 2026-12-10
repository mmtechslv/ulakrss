"""Feed subscription CRUD endpoints with shared feed deduplication and SSRF validation."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ulakrss.auth.dependencies import AuthContext, require_any_scope, require_scope
from ulakrss.config import Settings, get_settings
from ulakrss.core.ssrf import ResponseTooLargeError, SSRFBlockedError, validate_url
from ulakrss.db.models import Feed, Subscription, utcnow
from ulakrss.db.session import get_db_session
from ulakrss.repositories.jobs import claim_feed_for_manual_refresh
from ulakrss.schemas.feeds import (
    DiscoveredFeedRead,
    FeedDiscoverRequest,
    FeedRefreshResponse,
    OPMLImportRequest,
    OPMLImportResponse,
    SubscriptionCreate,
    SubscriptionRead,
    SubscriptionUpdate,
)
from ulakrss.services.discovery import DiscoveredFeed, discover_feeds_from_url
from ulakrss.services.opml import OPMLParseError, export_opml, parse_opml
from ulakrss.services.poller import PollResult, poll_feed

router = APIRouter(prefix="/subscriptions", tags=["subscriptions"])

URLValidator = Callable[[str], Awaitable[list[str]]]
FeedDiscoverer = Callable[[str], Awaitable[list[DiscoveredFeed]]]
FeedPoller = Callable[[AsyncSession, Feed, Settings], Awaitable[PollResult]]


def get_url_validator() -> URLValidator:
    """FastAPI dependency returning the SSRF URL validator (overrideable in tests)."""
    return validate_url


def get_feed_discoverer() -> FeedDiscoverer:
    """FastAPI dependency returning the SSRF-safe feed discoverer (overrideable in tests)."""
    return discover_feeds_from_url


async def _default_feed_poller(
    session: AsyncSession,
    feed: Feed,
    settings: Settings,
) -> PollResult:
    return await poll_feed(session, feed, settings=settings)


def get_feed_poller() -> FeedPoller:
    """FastAPI dependency returning the polite SSRF-safe feed poller (overrideable in tests)."""
    return _default_feed_poller


@router.get("", response_model=list[SubscriptionRead])
async def list_subscriptions(
    category: str | None = Query(default=None, max_length=128),
    auth: AuthContext = Depends(require_any_scope("feeds:read", "mcp")),
    session: AsyncSession = Depends(get_db_session),
) -> list[SubscriptionRead]:
    """List the authenticated user's feed subscriptions."""
    stmt = (
        select(Subscription)
        .options(selectinload(Subscription.feed))
        .where(Subscription.user_id == auth.user.id)
        .order_by(Subscription.created_at.desc())
    )
    if category is not None:
        stmt = stmt.where(Subscription.category == category)

    subs = (await session.execute(stmt)).scalars().all()
    return [SubscriptionRead.model_validate(sub) for sub in subs]


@router.post("", response_model=SubscriptionRead, status_code=status.HTTP_201_CREATED)
async def create_subscription(
    body: SubscriptionCreate,
    auth: AuthContext = Depends(require_scope("feeds:write")),
    session: AsyncSession = Depends(get_db_session),
    url_validator: URLValidator = Depends(get_url_validator),
) -> SubscriptionRead:
    """Subscribe the current user to an RSS/Atom feed, deduplicating the underlying Feed."""
    feed_url = str(body.url).strip()

    try:
        await url_validator(feed_url)
    except SSRFBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Feed URL rejected by SSRF policy: {exc}",
        ) from exc

    feed = (await session.execute(select(Feed).where(Feed.url == feed_url))).scalar_one_or_none()
    if feed is None:
        feed = Feed(url=feed_url, next_fetch_at=utcnow())
        session.add(feed)
        await session.flush()

    existing_sub = (
        await session.execute(
            select(Subscription).where(
                Subscription.user_id == auth.user.id,
                Subscription.feed_id == feed.id,
            )
        )
    ).scalar_one_or_none()
    if existing_sub is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Already subscribed to this feed.",
        )

    sub = Subscription(
        user_id=auth.user.id,
        feed_id=feed.id,
        custom_title=body.custom_title.strip() if body.custom_title else None,
        category=body.category.strip() if body.category else None,
        auto_archive_enabled=body.auto_archive_enabled,
    )
    session.add(sub)
    await session.commit()

    refreshed = (
        await session.execute(
            select(Subscription)
            .options(selectinload(Subscription.feed))
            .where(Subscription.id == sub.id)
        )
    ).scalar_one()
    return SubscriptionRead.model_validate(refreshed)


@router.post("/discover", response_model=list[DiscoveredFeedRead])
async def discover_feeds(
    body: FeedDiscoverRequest,
    _auth: AuthContext = Depends(require_scope("feeds:read")),
    discoverer: FeedDiscoverer = Depends(get_feed_discoverer),
) -> list[DiscoveredFeedRead]:
    """Discover RSS/Atom feed URLs from a website URL via SSRF-safe fetch."""
    target_url = str(body.url).strip()
    try:
        found = await discoverer(target_url)
    except SSRFBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"URL rejected by SSRF policy: {exc}",
        ) from exc
    except (httpx.HTTPError, ResponseTooLargeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to fetch target URL: {exc}",
        ) from exc

    return [
        DiscoveredFeedRead(url=item.url, title=item.title, content_type=item.content_type)
        for item in found
    ]


@router.post("/import/opml", response_model=OPMLImportResponse)
async def import_opml_subscriptions(
    body: OPMLImportRequest,
    auth: AuthContext = Depends(require_scope("feeds:write")),
    session: AsyncSession = Depends(get_db_session),
    url_validator: URLValidator = Depends(get_url_validator),
) -> OPMLImportResponse:
    """Bulk-import subscriptions from an OPML 2.0 XML document with SSRF validation."""
    try:
        items = parse_opml(body.opml_xml)
    except OPMLParseError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    imported = 0
    skipped_existing = 0
    rejected_ssrf = 0
    errors: list[str] = []
    now = utcnow()

    for item in items:
        try:
            await url_validator(item.url)
        except SSRFBlockedError as exc:
            rejected_ssrf += 1
            errors.append(f"{item.url}: {exc}")
            continue

        feed = (
            await session.execute(select(Feed).where(Feed.url == item.url))
        ).scalar_one_or_none()
        if feed is None:
            feed = Feed(url=item.url, title=item.title, next_fetch_at=now)
            session.add(feed)
            await session.flush()

        existing_sub = (
            await session.execute(
                select(Subscription).where(
                    Subscription.user_id == auth.user.id,
                    Subscription.feed_id == feed.id,
                )
            )
        ).scalar_one_or_none()
        if existing_sub is not None:
            skipped_existing += 1
            continue

        session.add(
            Subscription(
                user_id=auth.user.id,
                feed_id=feed.id,
                custom_title=item.title,
                category=item.category,
                auto_archive_enabled=False,
            )
        )
        imported += 1

    await session.commit()
    return OPMLImportResponse(
        imported=imported,
        skipped_existing=skipped_existing,
        rejected_ssrf=rejected_ssrf,
        errors=errors,
    )


@router.get("/export/opml")
async def export_opml_subscriptions(
    auth: AuthContext = Depends(require_scope("feeds:read")),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    """Export the authenticated user's subscriptions as an OPML 2.0 XML document."""
    stmt = (
        select(Subscription)
        .options(selectinload(Subscription.feed))
        .where(Subscription.user_id == auth.user.id)
        .order_by(Subscription.category.asc(), Subscription.created_at.asc())
    )
    subs = list((await session.execute(stmt)).scalars().all())
    xml_body = export_opml(subs)
    return Response(
        content=xml_body,
        media_type="application/xml; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="ulakrss-subscriptions.opml"'},
    )


@router.patch("/{subscription_id}", response_model=SubscriptionRead)
async def update_subscription(
    subscription_id: UUID,
    body: SubscriptionUpdate,
    auth: AuthContext = Depends(require_scope("feeds:write")),
    session: AsyncSession = Depends(get_db_session),
) -> SubscriptionRead:
    """Update subscription metadata (custom title, category, auto-archive toggle)."""
    stmt = (
        select(Subscription)
        .options(selectinload(Subscription.feed))
        .where(
            Subscription.id == subscription_id,
            Subscription.user_id == auth.user.id,
        )
    )
    sub = (await session.execute(stmt)).scalar_one_or_none()
    if sub is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription not found.",
        )

    updates = body.model_dump(exclude_unset=True)
    if "custom_title" in updates:
        sub.custom_title = updates["custom_title"].strip() if updates["custom_title"] else None
    if "category" in updates:
        sub.category = updates["category"].strip() if updates["category"] else None
    if "auto_archive_enabled" in updates and updates["auto_archive_enabled"] is not None:
        sub.auto_archive_enabled = bool(updates["auto_archive_enabled"])

    await session.commit()
    await session.refresh(sub)
    return SubscriptionRead.model_validate(sub)


@router.delete("/{subscription_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_subscription(
    subscription_id: UUID,
    auth: AuthContext = Depends(require_scope("feeds:write")),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    """Unsubscribe the current user from a feed (retaining shared feed for other users)."""
    stmt = select(Subscription).where(
        Subscription.id == subscription_id,
        Subscription.user_id == auth.user.id,
    )
    sub = (await session.execute(stmt)).scalar_one_or_none()
    if sub is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription not found.",
        )

    await session.delete(sub)
    await session.commit()


@router.post("/{subscription_id}/refresh", response_model=FeedRefreshResponse)
async def refresh_subscription_feed(
    subscription_id: UUID,
    auth: AuthContext = Depends(require_scope("feeds:write")),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    poller: FeedPoller = Depends(get_feed_poller),
) -> FeedRefreshResponse:
    """Trigger an immediate polite, SSRF-safe poll of a subscribed feed."""
    stmt = (
        select(Subscription)
        .options(selectinload(Subscription.feed))
        .where(
            Subscription.id == subscription_id,
            Subscription.user_id == auth.user.id,
        )
    )
    sub = (await session.execute(stmt)).scalar_one_or_none()
    if sub is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription not found.",
        )

    claimed_feed, skip_status, skip_error = await claim_feed_for_manual_refresh(
        session, sub.feed_id
    )
    if claimed_feed is None:
        return FeedRefreshResponse(
            feed_id=sub.feed_id,
            status=skip_status or "error",
            new_entries=0,
            http_status=None,
            error=skip_error,
        )

    try:
        result = await poller(session, claimed_feed, settings)
    except Exception:
        await session.rollback()
        fresh = await session.get(Feed, sub.feed_id)
        if fresh is not None:
            fresh.fetch_locked_until = None
            await session.commit()
        raise

    return FeedRefreshResponse(
        feed_id=sub.feed_id,
        status=result.status,
        new_entries=result.new_entries,
        http_status=result.http_status,
        error=result.error,
    )

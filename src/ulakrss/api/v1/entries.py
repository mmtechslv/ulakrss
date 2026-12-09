"""Cursor-paginated entry listing, full-text search, and read/star state endpoints."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.auth.dependencies import AuthContext, require_scope
from ulakrss.db.models import Entry, Feed, Subscription, UserEntryState, utcnow
from ulakrss.db.session import get_db_session
from ulakrss.repositories.search import get_search_repository
from ulakrss.schemas.common import CursorPage, decode_entry_cursor, encode_entry_cursor
from ulakrss.schemas.feeds import (
    BulkMarkReadRequest,
    BulkMarkReadResponse,
    EntryRead,
    EntryStateRead,
    EntryStateUpdate,
    EntryStatsRead,
)

router = APIRouter(prefix="/entries", tags=["entries"])


def _row_to_entry_read(
    entry: Entry,
    feed: Feed,
    subscription: Subscription,
    state: UserEntryState | None,
) -> EntryRead:
    return EntryRead(
        id=entry.id,
        feed_id=entry.feed_id,
        feed_title=subscription.custom_title or feed.title,
        guid=entry.guid,
        title=entry.title,
        url=entry.url,
        author=entry.author,
        content_html=entry.content_html,
        content_text=entry.content_text,
        published_at=entry.published_at,
        created_at=entry.created_at,
        is_read=state.is_read if state is not None else False,
        is_starred=state.is_starred if state is not None else False,
    )


@router.get("", response_model=CursorPage[EntryRead])
async def list_entries(
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None),
    feed_id: UUID | None = Query(default=None),
    category: str | None = Query(default=None, max_length=128),
    unread_only: bool = Query(default=False),
    starred_only: bool = Query(default=False),
    q: str | None = Query(default=None, min_length=1, max_length=256),
    auth: AuthContext = Depends(require_scope("feeds:read")),
    session: AsyncSession = Depends(get_db_session),
) -> CursorPage[EntryRead]:
    """List or full-text search entries across the current user's subscriptions."""
    if q:
        search_repo = get_search_repository(session)
        matched_ids = await search_repo.search_entry_ids(
            session,
            user_id=auth.user.id,
            query=q,
            feed_id=feed_id,
            limit=limit,
        )
        if not matched_ids:
            return CursorPage(items=[], next_cursor=None, has_more=False)

        stmt = (
            select(Entry, Feed, Subscription, UserEntryState)
            .join(Feed, Feed.id == Entry.feed_id)
            .join(
                Subscription,
                and_(
                    Subscription.feed_id == Entry.feed_id,
                    Subscription.user_id == auth.user.id,
                ),
            )
            .outerjoin(
                UserEntryState,
                and_(
                    UserEntryState.entry_id == Entry.id,
                    UserEntryState.user_id == auth.user.id,
                ),
            )
            .where(Entry.id.in_(matched_ids))
        )
        if category is not None:
            stmt = stmt.where(Subscription.category == category)
        if unread_only:
            stmt = stmt.where(
                or_(UserEntryState.is_read.is_(None), UserEntryState.is_read.is_(False))
            )
        if starred_only:
            stmt = stmt.where(UserEntryState.is_starred.is_(True))

        rows = (await session.execute(stmt)).all()
        by_id = {entry.id: (entry, feed, sub, state) for entry, feed, sub, state in rows}
        ordered_items = [
            _row_to_entry_read(*by_id[eid]) for eid in matched_ids if eid in by_id
        ]
        return CursorPage(items=ordered_items, next_cursor=None, has_more=False)

    stmt = (
        select(Entry, Feed, Subscription, UserEntryState)
        .join(Feed, Feed.id == Entry.feed_id)
        .join(
            Subscription,
            and_(
                Subscription.feed_id == Entry.feed_id,
                Subscription.user_id == auth.user.id,
            ),
        )
        .outerjoin(
            UserEntryState,
            and_(
                UserEntryState.entry_id == Entry.id,
                UserEntryState.user_id == auth.user.id,
            ),
        )
    )

    if feed_id is not None:
        stmt = stmt.where(Entry.feed_id == feed_id)
    if category is not None:
        stmt = stmt.where(Subscription.category == category)
    if unread_only:
        stmt = stmt.where(
            or_(UserEntryState.is_read.is_(None), UserEntryState.is_read.is_(False))
        )
    if starred_only:
        stmt = stmt.where(UserEntryState.is_starred.is_(True))

    if cursor:
        try:
            cursor_published_at, cursor_id = decode_entry_cursor(cursor)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        stmt = stmt.where(
            or_(
                Entry.published_at < cursor_published_at,
                and_(Entry.published_at == cursor_published_at, Entry.id < cursor_id),
            )
        )

    stmt = stmt.order_by(Entry.published_at.desc(), Entry.id.desc()).limit(limit + 1)
    rows = (await session.execute(stmt)).all()

    has_more = len(rows) > limit
    page_rows = rows[:limit]
    items = [_row_to_entry_read(entry, feed, sub, state) for entry, feed, sub, state in page_rows]

    next_cursor = None
    if has_more and page_rows:
        last_entry = page_rows[-1][0]
        next_cursor = encode_entry_cursor(last_entry.published_at, last_entry.id)

    return CursorPage(items=items, next_cursor=next_cursor, has_more=has_more)


@router.post("/mark-read", response_model=BulkMarkReadResponse)
async def bulk_mark_entries_read(
    body: BulkMarkReadRequest,
    auth: AuthContext = Depends(require_scope("feeds:write")),
    session: AsyncSession = Depends(get_db_session),
) -> BulkMarkReadResponse:
    """Mark all matching unread entries in the current user's subscriptions as read."""
    stmt = (
        select(Entry.id, UserEntryState)
        .join(
            Subscription,
            and_(
                Subscription.feed_id == Entry.feed_id,
                Subscription.user_id == auth.user.id,
            ),
        )
        .outerjoin(
            UserEntryState,
            and_(
                UserEntryState.entry_id == Entry.id,
                UserEntryState.user_id == auth.user.id,
            ),
        )
        .where(or_(UserEntryState.is_read.is_(None), UserEntryState.is_read.is_(False)))
    )
    if body.feed_id is not None:
        stmt = stmt.where(Entry.feed_id == body.feed_id)
    if body.category is not None:
        stmt = stmt.where(Subscription.category == body.category)
    if body.before is not None:
        stmt = stmt.where(Entry.published_at <= body.before)

    rows = (await session.execute(stmt)).all()
    now = utcnow()
    for entry_id, existing_state in rows:
        if existing_state is None:
            session.add(
                UserEntryState(
                    user_id=auth.user.id,
                    entry_id=entry_id,
                    is_read=True,
                    is_starred=False,
                    updated_at=now,
                )
            )
        else:
            existing_state.is_read = True
            existing_state.updated_at = now

    if rows:
        await session.commit()
    return BulkMarkReadResponse(updated_count=len(rows))


@router.get("/stats", response_model=EntryStatsRead)
async def get_entry_stats(
    auth: AuthContext = Depends(require_scope("feeds:read")),
    session: AsyncSession = Depends(get_db_session),
) -> EntryStatsRead:
    """Return unread and starred entry counts scoped to the current user's subscriptions."""
    unread_stmt = (
        select(Entry.feed_id, Subscription.category, func.count(Entry.id))
        .join(
            Subscription,
            and_(
                Subscription.feed_id == Entry.feed_id,
                Subscription.user_id == auth.user.id,
            ),
        )
        .outerjoin(
            UserEntryState,
            and_(
                UserEntryState.entry_id == Entry.id,
                UserEntryState.user_id == auth.user.id,
            ),
        )
        .where(or_(UserEntryState.is_read.is_(None), UserEntryState.is_read.is_(False)))
        .group_by(Entry.feed_id, Subscription.category)
    )
    unread_rows = (await session.execute(unread_stmt)).all()

    total_unread = 0
    unread_by_feed: dict[str, int] = {}
    unread_by_category: dict[str, int] = {}
    for feed_id, category, count in unread_rows:
        n = int(count)
        total_unread += n
        unread_by_feed[str(feed_id)] = n
        cat_key = category or "Uncategorized"
        unread_by_category[cat_key] = unread_by_category.get(cat_key, 0) + n

    starred_stmt = (
        select(func.count(UserEntryState.entry_id))
        .join(Entry, Entry.id == UserEntryState.entry_id)
        .join(
            Subscription,
            and_(
                Subscription.feed_id == Entry.feed_id,
                Subscription.user_id == auth.user.id,
            ),
        )
        .where(
            UserEntryState.user_id == auth.user.id,
            UserEntryState.is_starred.is_(True),
        )
    )
    total_starred = int((await session.execute(starred_stmt)).scalar_one())

    return EntryStatsRead(
        total_unread=total_unread,
        total_starred=total_starred,
        unread_by_feed=unread_by_feed,
        unread_by_category=unread_by_category,
    )


@router.get("/{entry_id}", response_model=EntryRead)
async def get_entry(
    entry_id: UUID,
    auth: AuthContext = Depends(require_scope("feeds:read")),
    session: AsyncSession = Depends(get_db_session),
) -> EntryRead:
    """Fetch a single entry if the authenticated user subscribes to its feed."""
    stmt = (
        select(Entry, Feed, Subscription, UserEntryState)
        .join(Feed, Feed.id == Entry.feed_id)
        .join(
            Subscription,
            and_(
                Subscription.feed_id == Entry.feed_id,
                Subscription.user_id == auth.user.id,
            ),
        )
        .outerjoin(
            UserEntryState,
            and_(
                UserEntryState.entry_id == Entry.id,
                UserEntryState.user_id == auth.user.id,
            ),
        )
        .where(Entry.id == entry_id)
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entry not found.")
    return _row_to_entry_read(*row)


@router.patch("/{entry_id}/state", response_model=EntryStateRead)
async def update_entry_state(
    entry_id: UUID,
    body: EntryStateUpdate,
    auth: AuthContext = Depends(require_scope("feeds:write")),
    session: AsyncSession = Depends(get_db_session),
) -> EntryStateRead:
    """Update read/starred state for an entry in the current user's subscriptions."""
    sub_check = (
        select(Entry.id)
        .join(
            Subscription,
            and_(
                Subscription.feed_id == Entry.feed_id,
                Subscription.user_id == auth.user.id,
            ),
        )
        .where(Entry.id == entry_id)
    )
    if (await session.execute(sub_check)).scalar_one_or_none() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entry not found.")

    state = await session.get(UserEntryState, (auth.user.id, entry_id))
    now = utcnow()
    if state is None:
        state = UserEntryState(
            user_id=auth.user.id,
            entry_id=entry_id,
            is_read=bool(body.is_read) if body.is_read is not None else False,
            is_starred=bool(body.is_starred) if body.is_starred is not None else False,
            updated_at=now,
        )
        session.add(state)
    else:
        if body.is_read is not None:
            state.is_read = body.is_read
        if body.is_starred is not None:
            state.is_starred = body.is_starred
        state.updated_at = now

    await session.commit()
    await session.refresh(state)
    return EntryStateRead(
        entry_id=state.entry_id,
        is_read=state.is_read,
        is_starred=state.is_starred,
        updated_at=state.updated_at,
    )

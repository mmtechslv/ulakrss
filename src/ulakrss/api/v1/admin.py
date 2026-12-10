"""IP-restricted local main_admin sign-in and single-admin OIDC delegation endpoints."""

from __future__ import annotations

import hmac
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.api.v1.ai_configs import (
    LLMURLValidator,
    get_ai_config_llm_client,
    get_llm_url_validator,
)
from ulakrss.auth.dependencies import require_admin, require_main_admin
from ulakrss.config import Settings, get_settings
from ulakrss.core.ratelimit import enforce_auth_rate_limit
from ulakrss.core.security import (
    SecretBox,
    SecurityConfigError,
    extract_client_ip,
    hash_password,
    is_ip_in_allowlist,
    verify_password,
)
from ulakrss.core.ssrf import SSRFBlockedError
from ulakrss.db.models import (
    AIGroup,
    DashboardSnapshot,
    Entry,
    EntryArchive,
    Feed,
    GlobalAIConfig,
    Subscription,
    SystemSettings,
    User,
    utcnow,
)
from ulakrss.db.session import get_db_session
from ulakrss.schemas.ai import (
    AIConfigTestResponse,
    AIGroupCreate,
    AIGroupRead,
    AIGroupUpdate,
    GlobalAIConfigCreate,
    GlobalAIConfigRead,
    GlobalAIConfigUpdate,
    GlobalRetagRequest,
    RetagResponse,
    SystemAISettingsRead,
    SystemAISettingsUpdate,
)
from ulakrss.schemas.auth import (
    AdminDiagnosticsResponse,
    AdminLoginRequest,
    AdminUserAIManagementUpdate,
    AdminUserListResponse,
    AdminUserRead,
    FeedHealthItem,
    JobQueueSummary,
    UserRead,
)
from ulakrss.services.ai.llm import LLMClient
from ulakrss.services.tagging import (
    get_or_create_system_settings,
    global_config_to_resolved,
    is_user_ai_managed,
    retag_entries_globally,
)

router = APIRouter(prefix="/admin", tags=["admin"])

MAIN_ADMIN_ISSUER = "local://admin"


def _to_admin_user_read(user: User, *, group_name: str | None = None) -> AdminUserRead:
    return AdminUserRead(
        id=user.id,
        oidc_issuer=user.oidc_issuer,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        ai_managed_by_admin=is_user_ai_managed(user),
        ai_group_id=user.ai_group_id,
        ai_group_name=group_name,
        has_logged_in=user.last_login_at is not None,
        last_login_at=user.last_login_at,
        created_at=user.created_at,
    )


@router.post("/auth/login", response_model=UserRead)
async def admin_password_login(
    body: AdminLoginRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> UserRead:
    """Dedicated password login endpoint exclusively for main_admin from allowed IPs/CIDRs."""
    peer_host = request.client.host if request.client else None
    client_ip = extract_client_ip(
        peer_host=peer_host,
        x_forwarded_for=request.headers.get("x-forwarded-for"),
        trusted_proxies=settings.trusted_proxy_ip_entries,
    )
    if not is_ip_in_allowlist(client_ip, settings.admin_allowed_ip_entries):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin login is not permitted from this source IP address.",
        )

    limiter, bucket_key = enforce_auth_rate_limit(
        request,
        scope="admin_login",
        settings=settings,
    )

    configured_user = (settings.admin_username or "").strip()
    configured_pass = (
        settings.admin_password.get_secret_value() if settings.admin_password else ""
    )
    if not configured_user or not configured_pass:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Local admin login is not configured on this server.",
        )

    provided_user = body.username.strip()
    provided_pass = body.password.get_secret_value()

    stmt = select(User).where(
        User.oidc_issuer == MAIN_ADMIN_ISSUER,
        User.oidc_sub == configured_user,
    )
    existing = (await session.execute(stmt)).scalar_one_or_none()

    user_ok = hmac.compare_digest(provided_user, configured_user)
    if existing is not None and existing.password_hash:
        pass_ok = verify_password(provided_pass, existing.password_hash) or hmac.compare_digest(
            provided_pass, configured_pass
        )
    else:
        pass_ok = hmac.compare_digest(provided_pass, configured_pass)

    if not (user_ok and pass_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid admin credentials.",
        )

    now = utcnow()
    if existing is None:
        user = User(
            oidc_issuer=MAIN_ADMIN_ISSUER,
            oidc_sub=configured_user,
            email=None,
            display_name=configured_user,
            role="main_admin",
            password_hash=hash_password(configured_pass),
            last_login_at=now,
        )
        session.add(user)
    else:
        user = existing
        user.role = "main_admin"
        user.last_login_at = now
        if not user.password_hash or not verify_password(configured_pass, user.password_hash):
            user.password_hash = hash_password(configured_pass)

    await session.commit()
    await session.refresh(user)
    limiter.reset(bucket_key)

    try:
        box = SecretBox.from_settings(settings)
        session_token = box.encrypt_json({"user_id": str(user.id)})
    except SecurityConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    cookie_domain = settings.session_cookie_domain.strip() or None
    response.set_cookie(
        key=settings.session_cookie_name,
        value=session_token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
        domain=cookie_domain,
    )
    return UserRead.model_validate(user)


@router.get("/users", response_model=AdminUserListResponse)
async def list_users_for_admin(
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminUserListResponse:
    """List users, their login status, and which OIDC user holds the delegated admin role."""
    stmt = select(User).order_by(User.created_at.desc())
    users = list((await session.execute(stmt)).scalars().all())
    group_names = {
        g.id: g.name for g in (await session.execute(select(AIGroup))).scalars().all()
    }
    # Sort so main_admin and recently logged-in users surface cleanly at the top
    users.sort(
        key=lambda u: (
            0 if u.role == "main_admin" else (1 if u.role == "admin" else 2),
            0 if u.last_login_at is not None else 1,
            -(u.last_login_at.timestamp() if u.last_login_at else u.created_at.timestamp()),
        )
    )
    delegated = next((u.id for u in users if u.role == "admin"), None)
    return AdminUserListResponse(
        users=[
            _to_admin_user_read(
                u,
                group_name=group_names.get(u.ai_group_id) if u.ai_group_id else None,
            )
            for u in users
        ],
        delegated_admin_id=delegated,
        max_delegated_admins=1,
    )


@router.patch("/users/{user_id}/ai-management", response_model=AdminUserRead)
async def update_user_ai_management(
    user_id: UUID,
    body: AdminUserAIManagementUpdate,
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminUserRead:
    """Assign a user to a managed AI group and/or toggle admin-managed AI lockout."""
    target = await session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    updates = body.model_dump(exclude_unset=True)
    group_name: str | None = None

    if "ai_group_id" in updates:
        next_group_id = updates["ai_group_id"]
        if next_group_id is not None:
            group = await session.get(AIGroup, next_group_id)
            if group is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="AI group not found."
                )
            target.ai_group_id = next_group_id
            target.ai_managed_by_admin = True
            group_name = group.name
        else:
            target.ai_group_id = None

    if "ai_managed_by_admin" in updates and updates["ai_managed_by_admin"] is not None:
        managed_flag = bool(updates["ai_managed_by_admin"])
        target.ai_managed_by_admin = managed_flag
        if not managed_flag:
            target.ai_group_id = None
            group_name = None

    await session.commit()
    await session.refresh(target)
    if target.ai_group_id is not None and group_name is None:
        grp = await session.get(AIGroup, target.ai_group_id)
        group_name = grp.name if grp else None
    return _to_admin_user_read(target, group_name=group_name)


@router.post("/users/{user_id}/delegate-admin", response_model=AdminUserRead)
async def delegate_admin_role(
    user_id: UUID,
    _main_admin: User = Depends(require_main_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminUserRead:
    """Delegate the single admin role to an OIDC user who has already signed in."""
    target = await session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    if target.role == "main_admin" or target.oidc_issuer == MAIN_ADMIN_ISSUER:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delegate admin role to the local main_admin account.",
        )

    if target.last_login_at is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User must log in via OIDC at least once before being assigned admin.",
        )

    if target.role == "admin":
        return _to_admin_user_read(target)

    existing_delegated_stmt = select(User).where(
        User.role == "admin",
        User.id != target.id,
    )
    existing_delegated = (await session.execute(existing_delegated_stmt)).scalar_one_or_none()
    if existing_delegated is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Only 1 delegated admin is allowed. "
                "Revoke the existing delegated admin before assigning another user."
            ),
        )

    target.role = "admin"
    await session.commit()
    await session.refresh(target)
    return _to_admin_user_read(target)


@router.delete("/users/{user_id}/delegate-admin", response_model=AdminUserRead)
async def revoke_delegated_admin_role(
    user_id: UUID,
    _main_admin: User = Depends(require_main_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminUserRead:
    """Revoke the delegated admin role from an OIDC user back to standard 'user'."""
    target = await session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    if target.role == "main_admin":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot revoke role from the main_admin account.",
        )

    if target.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User does not currently hold the delegated admin role.",
        )

    target.role = "user"
    await session.commit()
    await session.refresh(target)
    return _to_admin_user_read(target)


def _summarize_job_statuses(rows: list[tuple[str, int]]) -> JobQueueSummary:
    counts = {status_name: int(count) for status_name, count in rows}
    return JobQueueSummary(
        pending=counts.get("pending", 0),
        generating=counts.get("generating", 0),
        completed=counts.get("completed", 0),
        failed=counts.get("failed", 0),
    )


@router.get("/diagnostics", response_model=AdminDiagnosticsResponse)
async def get_admin_diagnostics(
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminDiagnosticsResponse:
    """Return system-wide feed health, failure backoff status, and worker job queue counts."""
    now = utcnow()
    dialect = session.get_bind().dialect.name

    total_users = int((await session.execute(select(func.count(User.id)))).scalar_one())
    total_feeds = int((await session.execute(select(func.count(Feed.id)))).scalar_one())
    total_entries = int((await session.execute(select(func.count(Entry.id)))).scalar_one())

    snap_rows = list(
        (
            await session.execute(
                select(DashboardSnapshot.status, func.count(DashboardSnapshot.id)).group_by(
                    DashboardSnapshot.status
                )
            )
        ).all()
    )
    arch_rows = list(
        (
            await session.execute(
                select(EntryArchive.status, func.count(EntryArchive.id)).group_by(
                    EntryArchive.status
                )
            )
        ).all()
    )

    sub_counts = {
        feed_id: int(count)
        for feed_id, count in (
            await session.execute(
                select(Subscription.feed_id, func.count(Subscription.id)).group_by(
                    Subscription.feed_id
                )
            )
        ).all()
    }
    entry_counts = {
        feed_id: int(count)
        for feed_id, count in (
            await session.execute(
                select(Entry.feed_id, func.count(Entry.id)).group_by(Entry.feed_id)
            )
        ).all()
    }

    all_feeds = list((await session.execute(select(Feed))).scalars().all())
    all_feeds.sort(
        key=lambda f: (
            -f.failure_count,
            0 if f.next_fetch_at <= now else 1,
            f.last_fetched_at.timestamp() if f.last_fetched_at else 0.0,
        )
    )

    feed_items = [
        FeedHealthItem(
            id=f.id,
            url=f.url,
            title=f.title,
            subscriber_count=sub_counts.get(f.id, 0),
            entry_count=entry_counts.get(f.id, 0),
            failure_count=f.failure_count,
            last_fetched_at=f.last_fetched_at,
            next_fetch_at=f.next_fetch_at,
            is_due=f.next_fetch_at <= now,
        )
        for f in all_feeds
    ]

    return AdminDiagnosticsResponse(
        database_dialect=dialect,
        total_users=total_users,
        total_feeds=total_feeds,
        total_entries=total_entries,
        failing_feeds_count=sum(1 for f in feed_items if f.failure_count > 0),
        due_feeds_count=sum(1 for f in feed_items if f.is_due),
        snapshots=_summarize_job_statuses(snap_rows),
        archives=_summarize_job_statuses(arch_rows),
        feeds=feed_items,
    )


@router.post("/feeds/{feed_id}/reset-backoff", response_model=FeedHealthItem)
async def reset_feed_backoff(
    feed_id: UUID,
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> FeedHealthItem:
    """Clear a feed's exponential failure backoff and schedule it for immediate worker polling."""
    feed = await session.get(Feed, feed_id)
    if feed is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Feed not found.")

    now = utcnow()
    feed.failure_count = 0
    feed.next_fetch_at = now
    feed.fetch_locked_until = None
    await session.commit()
    await session.refresh(feed)

    sub_count = int(
        (
            await session.execute(
                select(func.count(Subscription.id)).where(Subscription.feed_id == feed.id)
            )
        ).scalar_one()
    )
    entry_count = int(
        (
            await session.execute(select(func.count(Entry.id)).where(Entry.feed_id == feed.id))
        ).scalar_one()
    )

    return FeedHealthItem(
        id=feed.id,
        url=feed.url,
        title=feed.title,
        subscriber_count=sub_count,
        entry_count=entry_count,
        failure_count=feed.failure_count,
        last_fetched_at=feed.last_fetched_at,
        next_fetch_at=feed.next_fetch_at,
        is_due=True,
    )


# ---------------------------------------------------------------------------
# Global AI Providers, System Tagging Settings & Managed AI Groups
# ---------------------------------------------------------------------------


def _to_global_ai_read(cfg: GlobalAIConfig) -> GlobalAIConfigRead:
    return GlobalAIConfigRead(
        id=cfg.id,
        name=cfg.name,
        provider=cfg.provider,
        model_name=cfg.model_name,
        base_url=cfg.base_url,
        has_api_key=bool(cfg.encrypted_api_key),
        is_default=cfg.is_default,
        created_at=cfg.created_at,
        updated_at=cfg.updated_at,
    )


def _to_system_settings_read(row: SystemSettings) -> SystemAISettingsRead:
    method = row.tagging_method if row.tagging_method in {"yake", "ai"} else "yake"
    return SystemAISettingsRead(
        default_global_ai_config_id=row.default_global_ai_config_id,
        tagging_method=method,  # type: ignore[arg-type]
        tagging_ai_config_id=row.tagging_ai_config_id,
        tagging_model_override=row.tagging_model_override,
        tagging_max_tags=row.tagging_max_tags,
        updated_at=row.updated_at,
    )


@router.get("/ai-configs", response_model=list[GlobalAIConfigRead])
async def list_global_ai_configs(
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> list[GlobalAIConfigRead]:
    """List admin-configured global AI providers."""
    stmt = select(GlobalAIConfig).order_by(
        GlobalAIConfig.is_default.desc(),
        GlobalAIConfig.updated_at.desc(),
    )
    configs = list((await session.execute(stmt)).scalars().all())
    return [_to_global_ai_read(c) for c in configs]


@router.post("/ai-configs", response_model=GlobalAIConfigRead, status_code=status.HTTP_201_CREATED)
async def create_global_ai_config(
    body: GlobalAIConfigCreate,
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    url_validator: LLMURLValidator = Depends(get_llm_url_validator),
) -> GlobalAIConfigRead:
    """Create a global AI provider config for managed users and/or global auto-tagging."""
    base_url = str(body.base_url).rstrip("/") if body.base_url else None
    if base_url:
        try:
            await url_validator(base_url, settings)
        except SSRFBlockedError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"AI base URL rejected by outbound policy: {exc}",
            ) from exc

    encrypted_key: str | None = None
    if body.api_key is not None and body.api_key.get_secret_value():
        try:
            box = SecretBox.from_settings(settings)
            encrypted_key = box.encrypt_secret(body.api_key.get_secret_value())
        except SecurityConfigError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(exc),
            ) from exc

    existing_count = int(
        (await session.execute(select(func.count(GlobalAIConfig.id)))).scalar_one()
    )
    make_default = bool(body.is_default or existing_count == 0)
    if make_default:
        existing_defaults = list(
            (
                await session.execute(
                    select(GlobalAIConfig).where(GlobalAIConfig.is_default.is_(True))
                )
            )
            .scalars()
            .all()
        )
        for item in existing_defaults:
            item.is_default = False

    now = utcnow()
    cfg = GlobalAIConfig(
        name=body.name.strip(),
        provider=body.provider.strip().lower(),
        model_name=body.model_name.strip(),
        base_url=base_url,
        encrypted_api_key=encrypted_key,
        is_default=make_default,
        created_at=now,
        updated_at=now,
    )
    session.add(cfg)
    await session.flush()

    if make_default:
        sys_settings = await get_or_create_system_settings(session)
        sys_settings.default_global_ai_config_id = cfg.id

    await session.commit()
    await session.refresh(cfg)
    return _to_global_ai_read(cfg)


@router.patch("/ai-configs/{config_id}", response_model=GlobalAIConfigRead)
async def update_global_ai_config(
    config_id: UUID,
    body: GlobalAIConfigUpdate,
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    url_validator: LLMURLValidator = Depends(get_llm_url_validator),
) -> GlobalAIConfigRead:
    """Update a global AI provider configuration."""
    cfg = await session.get(GlobalAIConfig, config_id)
    if cfg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Global AI config not found."
        )

    updates = body.model_dump(exclude_unset=True)
    if "name" in updates and updates["name"] is not None:
        cfg.name = str(updates["name"]).strip()
    if "provider" in updates and updates["provider"] is not None:
        cfg.provider = str(updates["provider"]).strip().lower()
    if "model_name" in updates and updates["model_name"] is not None:
        cfg.model_name = str(updates["model_name"]).strip()
    if "base_url" in updates:
        next_base_url = str(updates["base_url"]).rstrip("/") if updates["base_url"] else None
        if next_base_url:
            try:
                await url_validator(next_base_url, settings)
            except SSRFBlockedError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"AI base URL rejected by outbound policy: {exc}",
                ) from exc
        cfg.base_url = next_base_url
    if "api_key" in updates:
        if body.api_key is None or not body.api_key.get_secret_value():
            cfg.encrypted_api_key = None
        else:
            try:
                box = SecretBox.from_settings(settings)
                cfg.encrypted_api_key = box.encrypt_secret(body.api_key.get_secret_value())
            except SecurityConfigError as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=str(exc),
                ) from exc
    if updates.get("is_default") is True:
        others = list(
            (
                await session.execute(
                    select(GlobalAIConfig).where(GlobalAIConfig.id != cfg.id)
                )
            )
            .scalars()
            .all()
        )
        for item in others:
            item.is_default = False
        cfg.is_default = True
        sys_settings = await get_or_create_system_settings(session)
        sys_settings.default_global_ai_config_id = cfg.id
    elif updates.get("is_default") is False:
        cfg.is_default = False

    cfg.updated_at = utcnow()
    await session.commit()
    await session.refresh(cfg)
    return _to_global_ai_read(cfg)


@router.delete("/ai-configs/{config_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_global_ai_config(
    config_id: UUID,
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    """Delete a global AI provider configuration."""
    cfg = await session.get(GlobalAIConfig, config_id)
    if cfg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Global AI config not found."
        )
    await session.delete(cfg)
    await session.commit()


@router.post("/ai-configs/{config_id}/test", response_model=AIConfigTestResponse)
async def test_global_ai_config(
    config_id: UUID,
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    llm_client: LLMClient = Depends(get_ai_config_llm_client),
) -> AIConfigTestResponse:
    """Verify connectivity and credentials for a global AI provider config."""
    cfg = await session.get(GlobalAIConfig, config_id)
    if cfg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Global AI config not found."
        )
    try:
        resolved = global_config_to_resolved(cfg, settings=settings)
    except SecurityConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    ok, latency_ms, error = await llm_client.test_connection(resolved)
    return AIConfigTestResponse(
        ok=ok,
        model=resolved.litellm_model,
        latency_ms=latency_ms,
        error=error,
    )


@router.get("/ai-settings", response_model=SystemAISettingsRead)
async def get_system_ai_settings(
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> SystemAISettingsRead:
    """Return global default AI model and system-wide article tagging settings."""
    row = await get_or_create_system_settings(session)
    await session.commit()
    await session.refresh(row)
    return _to_system_settings_read(row)


@router.patch("/ai-settings", response_model=SystemAISettingsRead)
async def update_system_ai_settings(
    body: SystemAISettingsUpdate,
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> SystemAISettingsRead:
    """Update global default AI provider and YAKE vs mini-AI tagging settings."""
    row = await get_or_create_system_settings(session)
    updates = body.model_dump(exclude_unset=True)

    for field_name in ("default_global_ai_config_id", "tagging_ai_config_id"):
        if field_name in updates and updates[field_name] is not None:
            cfg = await session.get(GlobalAIConfig, updates[field_name])
            if cfg is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Referenced global AI config not found.",
                )

    if "default_global_ai_config_id" in updates:
        row.default_global_ai_config_id = updates["default_global_ai_config_id"]
    if "tagging_method" in updates and updates["tagging_method"] is not None:
        row.tagging_method = updates["tagging_method"]
    if "tagging_ai_config_id" in updates:
        row.tagging_ai_config_id = updates["tagging_ai_config_id"]
    if "tagging_model_override" in updates:
        raw_ovr = updates["tagging_model_override"]
        row.tagging_model_override = raw_ovr.strip() if raw_ovr else None
    if "tagging_max_tags" in updates and updates["tagging_max_tags"] is not None:
        row.tagging_max_tags = int(updates["tagging_max_tags"])

    await session.commit()
    await session.refresh(row)
    return _to_system_settings_read(row)


@router.post("/tagging/retag", response_model=RetagResponse)
async def retag_entries_admin(
    body: GlobalRetagRequest,
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    llm_client: LLMClient = Depends(get_ai_config_llm_client),
) -> RetagResponse:
    """Re-tag shared entries globally using current system YAKE/AI tagging settings."""
    count = await retag_entries_globally(
        session,
        limit=body.limit,
        only_untagged=body.only_untagged,
        settings=settings,
        llm_client=llm_client,
    )
    return RetagResponse(tagged_count=count)


def _to_ai_group_read(group: AIGroup, *, member_count: int) -> AIGroupRead:
    return AIGroupRead(
        id=group.id,
        name=group.name,
        description=group.description,
        ai_config_id=group.ai_config_id,
        tagging_method=group.tagging_method,
        tagging_ai_config_id=group.tagging_ai_config_id,
        tagging_model_override=group.tagging_model_override,
        member_count=member_count,
        created_at=group.created_at,
        updated_at=group.updated_at,
    )


@router.get("/ai-groups", response_model=list[AIGroupRead])
async def list_ai_groups(
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> list[AIGroupRead]:
    """List dedicated admin-managed AI groups with member counts."""
    groups = list(
        (await session.execute(select(AIGroup).order_by(AIGroup.name.asc()))).scalars().all()
    )
    counts = {
        group_id: int(count)
        for group_id, count in (
            await session.execute(
                select(User.ai_group_id, func.count(User.id))
                .where(User.ai_group_id.is_not(None))
                .group_by(User.ai_group_id)
            )
        ).all()
    }
    return [_to_ai_group_read(g, member_count=counts.get(g.id, 0)) for g in groups]


@router.post("/ai-groups", response_model=AIGroupRead, status_code=status.HTTP_201_CREATED)
async def create_ai_group(
    body: AIGroupCreate,
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AIGroupRead:
    """Create a dedicated AI group for admin-managed users."""
    name = body.name.strip()
    existing = (
        await session.execute(select(AIGroup.id).where(AIGroup.name == name))
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="AI group name already exists."
        )

    for cfg_id in (body.ai_config_id, body.tagging_ai_config_id):
        if cfg_id is not None and await session.get(GlobalAIConfig, cfg_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Referenced global AI config not found.",
            )

    now = utcnow()
    group = AIGroup(
        name=name,
        description=body.description.strip() if body.description else None,
        ai_config_id=body.ai_config_id,
        tagging_method=body.tagging_method,
        tagging_ai_config_id=body.tagging_ai_config_id,
        tagging_model_override=(
            body.tagging_model_override.strip() if body.tagging_model_override else None
        ),
        created_at=now,
        updated_at=now,
    )
    session.add(group)
    await session.commit()
    await session.refresh(group)
    return _to_ai_group_read(group, member_count=0)


@router.patch("/ai-groups/{group_id}", response_model=AIGroupRead)
async def update_ai_group(
    group_id: UUID,
    body: AIGroupUpdate,
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AIGroupRead:
    """Update a dedicated AI group's model bindings or tagging override."""
    group = await session.get(AIGroup, group_id)
    if group is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI group not found.")

    updates = body.model_dump(exclude_unset=True)
    for field_name in ("ai_config_id", "tagging_ai_config_id"):
        if (
            field_name in updates
            and updates[field_name] is not None
            and await session.get(GlobalAIConfig, updates[field_name]) is None
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Referenced global AI config not found.",
            )

    if "name" in updates and updates["name"] is not None:
        new_name = str(updates["name"]).strip()
        dup = (
            await session.execute(
                select(AIGroup.id).where(AIGroup.name == new_name, AIGroup.id != group.id)
            )
        ).scalar_one_or_none()
        if dup is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="AI group name already exists."
            )
        group.name = new_name
    if "description" in updates:
        group.description = updates["description"].strip() if updates["description"] else None
    if "ai_config_id" in updates:
        group.ai_config_id = updates["ai_config_id"]
    if "tagging_method" in updates and updates["tagging_method"] is not None:
        group.tagging_method = updates["tagging_method"]
    if "tagging_ai_config_id" in updates:
        group.tagging_ai_config_id = updates["tagging_ai_config_id"]
    if "tagging_model_override" in updates:
        raw_ovr = updates["tagging_model_override"]
        group.tagging_model_override = raw_ovr.strip() if raw_ovr else None

    group.updated_at = utcnow()
    await session.commit()
    await session.refresh(group)
    member_count = int(
        (
            await session.execute(
                select(func.count(User.id)).where(User.ai_group_id == group.id)
            )
        ).scalar_one()
    )
    return _to_ai_group_read(group, member_count=member_count)


@router.delete("/ai-groups/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_ai_group(
    group_id: UUID,
    _admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    """Delete an AI group (members remain managed or revert to global defaults)."""
    group = await session.get(AIGroup, group_id)
    if group is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI group not found.")
    await session.delete(group)
    await session.commit()

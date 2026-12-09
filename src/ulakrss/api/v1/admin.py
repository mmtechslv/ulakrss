"""IP-restricted local main_admin sign-in and single-admin OIDC delegation endpoints."""

from __future__ import annotations

import hmac
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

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
from ulakrss.db.models import User, utcnow
from ulakrss.db.session import get_db_session
from ulakrss.schemas.auth import (
    AdminLoginRequest,
    AdminUserListResponse,
    AdminUserRead,
    UserRead,
)

router = APIRouter(prefix="/admin", tags=["admin"])

MAIN_ADMIN_ISSUER = "local://admin"


def _to_admin_user_read(user: User) -> AdminUserRead:
    return AdminUserRead(
        id=user.id,
        oidc_issuer=user.oidc_issuer,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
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

    response.set_cookie(
        key=settings.session_cookie_name,
        value=session_token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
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
        users=[_to_admin_user_read(u) for u in users],
        delegated_admin_id=delegated,
        max_delegated_admins=1,
    )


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

"""OIDC authentication, session lifecycle, and Personal Access Token (PAT) endpoints."""

from __future__ import annotations

import hmac
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.auth.dependencies import AuthContext, get_current_user, require_scope
from ulakrss.auth.oidc import OIDCAuthError, OIDCClient, OIDCConfigError, upsert_oidc_user
from ulakrss.config import Settings, get_settings
from ulakrss.core.ratelimit import enforce_auth_rate_limit
from ulakrss.core.security import (
    SecretBox,
    SecurityConfigError,
    TokenValidationError,
    generate_pat,
    generate_refresh_token,
    hash_pat,
    mint_mobile_access_token,
)
from ulakrss.db.models import (
    AIGroup,
    GlobalAIConfig,
    RefreshToken,
    SystemSettings,
    User,
    UserAPIToken,
    utcnow,
)
from ulakrss.db.session import get_db_session
from ulakrss.schemas.auth import (
    APITokenCreate,
    APITokenCreateResponse,
    APITokenRead,
    MobileOIDCExchangeRequest,
    MobileRefreshRequest,
    MobileTokenPairResponse,
    UserRead,
)
from ulakrss.services.tagging import is_user_ai_managed, resolve_effective_tagging_summary

router = APIRouter(prefix="/auth", tags=["auth"])


def get_oidc_client(settings: Settings = Depends(get_settings)) -> OIDCClient:
    """FastAPI dependency returning an OIDCClient (overrideable in tests)."""
    return OIDCClient(settings)


@router.get("/oidc/login", status_code=status.HTTP_302_FOUND)
async def oidc_login(
    settings: Settings = Depends(get_settings),
    oidc_client: OIDCClient = Depends(get_oidc_client),
) -> RedirectResponse:
    """Initiate OIDC Authorization Code + PKCE login and store encrypted state cookie."""
    try:
        box = SecretBox.from_settings(settings)
        auth_url, state_payload = await oidc_client.build_authorization_request()
    except (OIDCConfigError, SecurityConfigError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except OIDCAuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    encrypted_state = box.encrypt_json(state_payload)
    response = RedirectResponse(url=auth_url, status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        key=settings.oidc_state_cookie_name,
        value=encrypted_state,
        max_age=settings.oidc_state_ttl_seconds,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
    )
    return response


@router.get("/oidc/callback", status_code=status.HTTP_302_FOUND)
async def oidc_callback(
    request: Request,
    code: str = Query(..., min_length=1),
    state: str = Query(..., min_length=1),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    oidc_client: OIDCClient = Depends(get_oidc_client),
) -> RedirectResponse:
    """Handle OIDC provider callback, JIT-provision the user, and issue session cookie."""
    raw_state_cookie = request.cookies.get(settings.oidc_state_cookie_name)
    if not raw_state_cookie:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing OIDC state cookie.",
        )

    try:
        box = SecretBox.from_settings(settings)
        state_payload = box.decrypt_json(
            raw_state_cookie,
            ttl_seconds=settings.oidc_state_ttl_seconds,
        )
    except (SecurityConfigError, TokenValidationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired OIDC state.",
        ) from exc

    expected_state = str(state_payload.get("state") or "")
    if not expected_state or not hmac.compare_digest(expected_state, state):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OIDC state mismatch.",
        )

    try:
        identity = await oidc_client.exchange_code(
            code=code,
            code_verifier=str(state_payload["code_verifier"]),
            expected_nonce=str(state_payload["nonce"]),
        )
    except OIDCConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except OIDCAuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc

    user = await upsert_oidc_user(session, identity)
    session_token = box.encrypt_json({"user_id": str(user.id)})

    redirect_target = (
        f"{settings.app_base_url.rstrip('/')}/" if settings.api_public_url else "/"
    )
    cookie_domain = settings.session_cookie_domain.strip() or None
    response = RedirectResponse(url=redirect_target, status_code=status.HTTP_302_FOUND)
    response.delete_cookie(
        key=settings.oidc_state_cookie_name,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
    )
    response.set_cookie(
        key=settings.session_cookie_name,
        value=session_token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
        domain=cookie_domain,
    )
    return response


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    response: Response,
    settings: Settings = Depends(get_settings),
) -> None:
    """Clear the authenticated web session cookie."""
    cookie_domain = settings.session_cookie_domain.strip() or None
    response.delete_cookie(
        key=settings.session_cookie_name,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
        domain=cookie_domain,
    )


@router.get("/mcp-check")
async def mcp_auth_check(
    auth: AuthContext = Depends(require_scope("mcp")),
) -> dict[str, str]:
    """Lightweight PAT + `mcp` scope verification endpoint for the standalone MCP service."""
    return {"status": "ok", "user_id": str(auth.user.id)}


async def _build_user_read(session: AsyncSession, user: User) -> UserRead:
    managed = is_user_ai_managed(user)
    group_name: str | None = None
    effective_ai_label: str | None = None

    if managed:
        global_cfg: GlobalAIConfig | None = None
        if user.ai_group_id is not None:
            group = await session.get(AIGroup, user.ai_group_id)
            if group is not None:
                group_name = group.name
                if group.ai_config_id is not None:
                    global_cfg = await session.get(GlobalAIConfig, group.ai_config_id)
        if global_cfg is None:
            sys_settings = await session.get(SystemSettings, "default")
            if sys_settings and sys_settings.default_global_ai_config_id:
                global_cfg = await session.get(
                    GlobalAIConfig, sys_settings.default_global_ai_config_id
                )
        if global_cfg is None:
            stmt = (
                select(GlobalAIConfig)
                .where(GlobalAIConfig.is_default.is_(True))
                .order_by(GlobalAIConfig.updated_at.desc())
                .limit(1)
            )
            global_cfg = (await session.execute(stmt)).scalar_one_or_none()
        if global_cfg is not None:
            effective_ai_label = (
                f"{global_cfg.name} ({global_cfg.provider}/{global_cfg.model_name})"
            )

    tagging_summary = await resolve_effective_tagging_summary(session, user)
    return UserRead(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        ai_managed_by_admin=managed,
        ai_group_id=user.ai_group_id,
        ai_group_name=group_name,
        effective_ai_label=effective_ai_label,
        effective_tagging_method=tagging_summary,
        last_login_at=user.last_login_at,
        created_at=user.created_at,
    )


@router.get("/me", response_model=UserRead)
async def get_me(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> UserRead:
    """Return the authenticated user's profile and effective AI governance state."""
    return await _build_user_read(session, current_user)


@router.get("/tokens", response_model=list[APITokenRead])
async def list_api_tokens(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[APITokenRead]:
    """List Personal Access Tokens belonging to the authenticated user."""
    stmt = (
        select(UserAPIToken)
        .where(UserAPIToken.user_id == current_user.id)
        .order_by(UserAPIToken.created_at.desc())
    )
    tokens = (await session.execute(stmt)).scalars().all()
    return [APITokenRead.model_validate(tok) for tok in tokens]


@router.post("/tokens", response_model=APITokenCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_api_token(
    body: APITokenCreate,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> APITokenCreateResponse:
    """Create a new Personal Access Token (raw token is returned only once)."""
    raw_token, token_hash = generate_pat()
    expires_at = (
        utcnow() + timedelta(days=body.expires_in_days) if body.expires_in_days else None
    )

    pat = UserAPIToken(
        user_id=current_user.id,
        name=body.name.strip(),
        token_hash=token_hash,
        scopes=sorted(set(body.scopes)),
        expires_at=expires_at,
    )
    session.add(pat)
    await session.commit()
    await session.refresh(pat)

    return APITokenCreateResponse(
        id=pat.id,
        name=pat.name,
        scopes=list(pat.scopes),
        last_used_at=pat.last_used_at,
        expires_at=pat.expires_at,
        created_at=pat.created_at,
        token=raw_token,
    )


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_api_token(
    token_id: UUID,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    """Revoke and delete a Personal Access Token owned by the authenticated user."""
    stmt = select(UserAPIToken).where(
        UserAPIToken.id == token_id,
        UserAPIToken.user_id == current_user.id,
    )
    pat = (await session.execute(stmt)).scalar_one_or_none()
    if pat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API token not found.")

    await session.delete(pat)
    await session.commit()


# ---------------------------------------------------------------------------
# Mobile / Flutter OIDC PKCE + Rotating Refresh Token Endpoints
# ---------------------------------------------------------------------------


async def _lock_refresh_token_family(session: AsyncSession, family_id: UUID) -> None:
    """Serialize concurrent refresh/logout operations on the same token family in PostgreSQL."""
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(
            select(RefreshToken.id)
            .where(RefreshToken.family_id == family_id)
            .order_by(RefreshToken.id.asc())
            .with_for_update()
        )


async def _issue_mobile_token_pair(
    session: AsyncSession,
    *,
    user: User,
    settings: Settings,
    family_id: UUID | None = None,
    token_id: UUID | None = None,
) -> tuple[MobileTokenPairResponse, RefreshToken]:
    try:
        access_token, expires_in = mint_mobile_access_token(user.id, settings)
    except SecurityConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    raw_refresh, refresh_hash = generate_refresh_token()
    now = utcnow()
    refresh_row = RefreshToken(
        id=token_id or uuid4(),
        user_id=user.id,
        family_id=family_id or uuid4(),
        token_hash=refresh_hash,
        expires_at=now + timedelta(seconds=settings.refresh_token_ttl_seconds),
        created_at=now,
    )
    session.add(refresh_row)
    await session.flush()

    response = MobileTokenPairResponse(
        access_token=access_token,
        refresh_token=raw_refresh,
        token_type="bearer",
        expires_in=expires_in,
        user=UserRead.model_validate(user),
    )
    return response, refresh_row


@router.post("/mobile/oidc/exchange", response_model=MobileTokenPairResponse)
async def mobile_oidc_exchange(
    body: MobileOIDCExchangeRequest,
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    oidc_client: OIDCClient = Depends(get_oidc_client),
) -> MobileTokenPairResponse:
    """Exchange a Flutter OIDC PKCE deep-link code for a JWT + rotating refresh token."""
    if body.redirect_uri not in settings.allowed_mobile_redirect_uris:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Disallowed mobile redirect_uri.",
        )

    try:
        identity = await oidc_client.exchange_code(
            code=body.code,
            code_verifier=body.code_verifier,
            expected_nonce=body.nonce,
            redirect_uri=body.redirect_uri,
        )
    except OIDCConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except OIDCAuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc

    user = await upsert_oidc_user(session, identity)
    pair, _ = await _issue_mobile_token_pair(session, user=user, settings=settings)
    await session.commit()
    return pair


@router.post("/mobile/refresh", response_model=MobileTokenPairResponse)
async def mobile_refresh_token(
    body: MobileRefreshRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> MobileTokenPairResponse:
    """Rotate a mobile refresh token with replay-attack family revocation."""
    enforce_auth_rate_limit(
        request,
        scope="mobile_refresh",
        settings=settings,
    )
    token_hash = hash_pat(body.refresh_token.strip())
    stmt = select(RefreshToken).where(RefreshToken.token_hash == token_hash)
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token.",
        )

    await _lock_refresh_token_family(session, existing.family_id)
    existing = (
        await session.execute(
            select(RefreshToken)
            .where(RefreshToken.id == existing.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token.",
        )

    now = utcnow()
    if existing.revoked_at is not None:
        # Replay of a rotated/revoked token: revoke the entire token family immediately.
        await session.execute(
            update(RefreshToken)
            .where(
                RefreshToken.family_id == existing.family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token reuse detected; session family revoked.",
        )

    if existing.expires_at <= now:
        existing.revoked_at = now
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token expired.",
        )

    user = await session.get(User, existing.user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token user not found.",
        )

    replacement_id = uuid4()
    consume_res = await session.execute(
        update(RefreshToken)
        .where(
            RefreshToken.id == existing.id,
            RefreshToken.revoked_at.is_(None),
            RefreshToken.expires_at > now,
        )
        .values(revoked_at=now, replaced_by_id=replacement_id)
    )
    if consume_res.rowcount != 1:
        await session.execute(
            update(RefreshToken)
            .where(
                RefreshToken.family_id == existing.family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token reuse detected; session family revoked.",
        )

    pair, _replacement = await _issue_mobile_token_pair(
        session,
        user=user,
        settings=settings,
        family_id=existing.family_id,
        token_id=replacement_id,
    )
    await session.commit()
    return pair


@router.post("/mobile/logout", status_code=status.HTTP_204_NO_CONTENT)
async def mobile_logout(
    body: MobileRefreshRequest,
    session: AsyncSession = Depends(get_db_session),
) -> None:
    """Revoke a mobile refresh token and its entire rotation family."""
    token_hash = hash_pat(body.refresh_token.strip())
    stmt = select(RefreshToken).where(RefreshToken.token_hash == token_hash)
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing is None:
        return

    await _lock_refresh_token_family(session, existing.family_id)
    now = utcnow()
    await session.execute(
        update(RefreshToken)
        .where(
            RefreshToken.family_id == existing.family_id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    await session.commit()

"""BYOK AI provider & article auto-tagging settings endpoints (locked when admin-managed)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.auth.dependencies import AuthContext, require_scope
from ulakrss.config import Settings, get_settings
from ulakrss.core.security import SecretBox, SecurityConfigError
from ulakrss.core.ssrf import SSRFBlockedError, validate_llm_base_url
from ulakrss.db.models import User, UserAIConfig, utcnow
from ulakrss.db.session import get_db_session
from ulakrss.schemas.ai import (
    AIConfigCreate,
    AIConfigRead,
    AIConfigTestResponse,
    AIConfigUpdate,
    RetagResponse,
    UserTaggingSettingsRead,
    UserTaggingSettingsUpdate,
)
from ulakrss.services.ai.dashboards import resolve_user_ai_config
from ulakrss.services.ai.llm import LiteLLMClient, LLMClient
from ulakrss.services.tagging import (
    is_user_ai_managed,
    resolve_effective_tagging_summary,
    retag_entries_for_user,
)

router = APIRouter(prefix="/ai-configs", tags=["ai-configs"])

LLMURLValidator = Callable[[str, Settings], Awaitable[list[str]]]


async def _default_llm_url_validator(url: str, settings: Settings) -> list[str]:
    return await validate_llm_base_url(
        url,
        allowed_private_endpoints=settings.allowed_llm_private_endpoints,
    )


def get_llm_url_validator() -> LLMURLValidator:
    """FastAPI dependency validating custom LLM base URLs (overrideable in tests)."""
    return _default_llm_url_validator


def get_ai_config_llm_client(settings: Settings = Depends(get_settings)) -> LLMClient:
    """FastAPI dependency returning the LLMClient for connection testing and tagging."""
    return LiteLLMClient(settings=settings)


def _ensure_not_admin_managed(user: User) -> None:
    if is_user_ai_managed(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI provider and tagging settings are managed by your administrator.",
        )


def _to_read(cfg: UserAIConfig) -> AIConfigRead:
    return AIConfigRead(
        id=cfg.id,
        provider=cfg.provider,
        model_name=cfg.model_name,
        base_url=cfg.base_url,
        has_api_key=bool(cfg.encrypted_api_key),
        created_at=cfg.created_at,
        updated_at=cfg.updated_at,
    )


@router.get("/tagging", response_model=UserTaggingSettingsRead)
async def get_user_tagging_settings(
    auth: AuthContext = Depends(require_scope("ai:read")),
    session: AsyncSession = Depends(get_db_session),
) -> UserTaggingSettingsRead:
    """Return the user's automatic article tagging configuration and effective mode."""
    eff = await resolve_effective_tagging_summary(session, auth.user)
    method = auth.user.tagging_method
    normalized_method = method if method in {"default", "yake", "ai"} else "default"
    return UserTaggingSettingsRead(
        managed_by_admin=is_user_ai_managed(auth.user),
        tagging_method=normalized_method,  # type: ignore[arg-type]
        tagging_ai_config_id=auth.user.tagging_ai_config_id,
        tagging_model_override=auth.user.tagging_model_override,
        tagging_max_tags=auth.user.tagging_max_tags,
        effective_method=eff,
    )


@router.patch("/tagging", response_model=UserTaggingSettingsRead)
async def update_user_tagging_settings(
    body: UserTaggingSettingsUpdate,
    auth: AuthContext = Depends(require_scope("ai:write")),
    session: AsyncSession = Depends(get_db_session),
) -> UserTaggingSettingsRead:
    """Update personal automatic article tagging settings (YAKE or BYOK mini model)."""
    _ensure_not_admin_managed(auth.user)
    updates = body.model_dump(exclude_unset=True)

    if "tagging_ai_config_id" in updates:
        cfg_id = updates["tagging_ai_config_id"]
        if cfg_id is not None:
            owned_stmt = select(UserAIConfig.id).where(
                UserAIConfig.id == cfg_id,
                UserAIConfig.user_id == auth.user.id,
            )
            if (await session.execute(owned_stmt)).scalar_one_or_none() is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Tagging AI config not found.",
                )
        auth.user.tagging_ai_config_id = cfg_id

    if "tagging_method" in updates and updates["tagging_method"] is not None:
        auth.user.tagging_method = updates["tagging_method"]

    if "tagging_model_override" in updates:
        raw_override = updates["tagging_model_override"]
        auth.user.tagging_model_override = raw_override.strip() if raw_override else None

    if "tagging_max_tags" in updates and updates["tagging_max_tags"] is not None:
        auth.user.tagging_max_tags = int(updates["tagging_max_tags"])

    await session.commit()
    await session.refresh(auth.user)
    eff = await resolve_effective_tagging_summary(session, auth.user)
    method = auth.user.tagging_method
    normalized_method = method if method in {"default", "yake", "ai"} else "default"
    return UserTaggingSettingsRead(
        managed_by_admin=False,
        tagging_method=normalized_method,  # type: ignore[arg-type]
        tagging_ai_config_id=auth.user.tagging_ai_config_id,
        tagging_model_override=auth.user.tagging_model_override,
        tagging_max_tags=auth.user.tagging_max_tags,
        effective_method=eff,
    )


@router.post("/tagging/retag", response_model=RetagResponse)
async def retag_user_recent_entries(
    auth: AuthContext = Depends(require_scope("ai:write")),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    llm_client: LLMClient = Depends(get_ai_config_llm_client),
) -> RetagResponse:
    """Apply the user's personal YAKE/AI tagging configuration to their recent entries."""
    _ensure_not_admin_managed(auth.user)
    count = await retag_entries_for_user(
        session,
        auth.user,
        settings=settings,
        llm_client=llm_client,
    )
    return RetagResponse(tagged_count=count)


@router.get("", response_model=list[AIConfigRead])
async def list_ai_configs(
    auth: AuthContext = Depends(require_scope("ai:read")),
    session: AsyncSession = Depends(get_db_session),
) -> list[AIConfigRead]:
    """List personal BYOK AI provider configs (empty when user is managed by admin)."""
    if is_user_ai_managed(auth.user):
        return []
    stmt = (
        select(UserAIConfig)
        .where(UserAIConfig.user_id == auth.user.id)
        .order_by(UserAIConfig.updated_at.desc())
    )
    configs = (await session.execute(stmt)).scalars().all()
    return [_to_read(cfg) for cfg in configs]


@router.post("", response_model=AIConfigRead, status_code=status.HTTP_201_CREATED)
async def create_ai_config(
    body: AIConfigCreate,
    auth: AuthContext = Depends(require_scope("ai:write")),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    url_validator: LLMURLValidator = Depends(get_llm_url_validator),
) -> AIConfigRead:
    """Create a BYOK AI configuration, encrypting any supplied API key with Fernet."""
    _ensure_not_admin_managed(auth.user)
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

    now = utcnow()
    cfg = UserAIConfig(
        user_id=auth.user.id,
        provider=body.provider.strip().lower(),
        model_name=body.model_name.strip(),
        base_url=base_url,
        encrypted_api_key=encrypted_key,
        created_at=now,
        updated_at=now,
    )
    session.add(cfg)
    await session.commit()
    await session.refresh(cfg)
    return _to_read(cfg)


@router.patch("/{config_id}", response_model=AIConfigRead)
async def update_ai_config(
    config_id: UUID,
    body: AIConfigUpdate,
    auth: AuthContext = Depends(require_scope("ai:write")),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    url_validator: LLMURLValidator = Depends(get_llm_url_validator),
) -> AIConfigRead:
    """Update a BYOK AI provider configuration owned by the authenticated user."""
    _ensure_not_admin_managed(auth.user)
    stmt = select(UserAIConfig).where(
        UserAIConfig.id == config_id,
        UserAIConfig.user_id == auth.user.id,
    )
    cfg = (await session.execute(stmt)).scalar_one_or_none()
    if cfg is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI config not found.")

    updates = body.model_dump(exclude_unset=True)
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

    cfg.updated_at = utcnow()
    await session.commit()
    await session.refresh(cfg)
    return _to_read(cfg)


@router.delete("/{config_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_ai_config(
    config_id: UUID,
    auth: AuthContext = Depends(require_scope("ai:write")),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    """Delete a BYOK AI provider configuration owned by the authenticated user."""
    _ensure_not_admin_managed(auth.user)
    stmt = select(UserAIConfig).where(
        UserAIConfig.id == config_id,
        UserAIConfig.user_id == auth.user.id,
    )
    cfg = (await session.execute(stmt)).scalar_one_or_none()
    if cfg is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI config not found.")

    if auth.user.tagging_ai_config_id == config_id:
        auth.user.tagging_ai_config_id = None
        if auth.user.tagging_method == "ai":
            auth.user.tagging_method = "default"

    await session.delete(cfg)
    await session.commit()


@router.post("/{config_id}/test", response_model=AIConfigTestResponse)
async def test_ai_config(
    config_id: UUID,
    auth: AuthContext = Depends(require_scope("ai:write")),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    llm_client: LLMClient = Depends(get_ai_config_llm_client),
) -> AIConfigTestResponse:
    """Verify connectivity and credentials for a saved BYOK AI provider config."""
    _ensure_not_admin_managed(auth.user)
    stmt = select(UserAIConfig).where(
        UserAIConfig.id == config_id,
        UserAIConfig.user_id == auth.user.id,
    )
    cfg = (await session.execute(stmt)).scalar_one_or_none()
    if cfg is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI config not found.")

    try:
        resolved = await resolve_user_ai_config(
            session,
            user_id=auth.user.id,
            settings=settings,
            ai_config_id=config_id,
        )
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

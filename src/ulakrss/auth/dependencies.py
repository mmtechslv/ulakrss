"""FastAPI authentication dependencies for encrypted session cookies and Bearer PATs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.config import Settings, get_settings
from ulakrss.core.security import (
    PAT_PREFIX,
    SecretBox,
    SecurityConfigError,
    TokenValidationError,
    hash_pat,
    verify_mobile_access_token,
)
from ulakrss.db.models import User, UserAPIToken, utcnow
from ulakrss.db.session import get_db_session


@dataclass(frozen=True, slots=True)
class AuthContext:
    user: User
    auth_method: Literal["session", "pat", "jwt"]
    scopes: frozenset[str]


def _unauthorized(detail: str = "Authentication required.") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def _authenticate_pat(
    session: AsyncSession,
    raw_token: str,
) -> AuthContext:
    token_hash = hash_pat(raw_token)
    stmt = select(UserAPIToken).where(UserAPIToken.token_hash == token_hash)
    pat = (await session.execute(stmt)).scalar_one_or_none()
    if pat is None:
        raise _unauthorized("Invalid API token.")

    now = utcnow()
    if pat.expires_at is not None and pat.expires_at <= now:
        raise _unauthorized("API token has expired.")

    user = await session.get(User, pat.user_id)
    if user is None:
        raise _unauthorized("API token owner no longer exists.")

    pat.last_used_at = now
    await session.commit()

    scopes = frozenset(pat.scopes or [])
    return AuthContext(user=user, auth_method="pat", scopes=scopes)


async def _authenticate_session_cookie(
    session: AsyncSession,
    cookie_value: str,
    settings: Settings,
) -> AuthContext:
    try:
        box = SecretBox.from_settings(settings)
        payload = box.decrypt_json(cookie_value, ttl_seconds=settings.session_ttl_seconds)
        user_id = UUID(str(payload["user_id"]))
    except (SecurityConfigError, TokenValidationError, KeyError, ValueError) as exc:
        raise _unauthorized("Invalid or expired session.") from exc

    user = await session.get(User, user_id)
    if user is None:
        raise _unauthorized("Session user not found.")

    return AuthContext(user=user, auth_method="session", scopes=frozenset({"*"}))


async def _authenticate_mobile_jwt(
    session: AsyncSession,
    raw_token: str,
    settings: Settings,
) -> AuthContext:
    try:
        user_id = verify_mobile_access_token(raw_token, settings)
    except (SecurityConfigError, TokenValidationError) as exc:
        raise _unauthorized("Invalid or expired access token.") from exc

    user = await session.get(User, user_id)
    if user is None:
        raise _unauthorized("Token user no longer exists.")

    return AuthContext(user=user, auth_method="jwt", scopes=frozenset({"*"}))


async def get_auth_context(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> AuthContext:
    """Resolve authenticated user from Bearer PAT / Mobile JWT or encrypted session cookie."""
    auth_header = request.headers.get("authorization")
    if auth_header:
        scheme, _, token = auth_header.partition(" ")
        cleaned = token.strip()
        if scheme.lower() != "bearer" or not cleaned:
            raise _unauthorized("Invalid Authorization header.")
        if cleaned.startswith(PAT_PREFIX):
            return await _authenticate_pat(session, cleaned)
        return await _authenticate_mobile_jwt(session, cleaned, settings)

    cookie_value = request.cookies.get(settings.session_cookie_name)
    if cookie_value:
        return await _authenticate_session_cookie(session, cookie_value, settings)

    raise _unauthorized()


async def get_current_user(auth: AuthContext = Depends(get_auth_context)) -> User:
    """Return the currently authenticated User."""
    return auth.user


def require_scope(scope: str) -> Callable[..., AuthContext]:
    """Dependency factory enforcing a required scope on PAT requests."""

    async def _checker(auth: AuthContext = Depends(get_auth_context)) -> AuthContext:
        if auth.auth_method in {"session", "jwt"} or "*" in auth.scopes or scope in auth.scopes:
            return auth
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Token is missing required scope: {scope!r}.",
        )

    return _checker


def require_any_scope(*scopes: str) -> Callable[..., AuthContext]:
    """Dependency factory allowing PAT requests carrying any one of the given scopes."""
    allowed = frozenset(scopes)

    async def _checker(auth: AuthContext = Depends(get_auth_context)) -> AuthContext:
        if auth.auth_method in {"session", "jwt"} or "*" in auth.scopes or (auth.scopes & allowed):
            return auth
        joined = ", ".join(sorted(allowed))
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Token is missing required scope (need one of: {joined}).",
        )

    return _checker


async def require_admin(current_user: User = Depends(get_current_user)) -> User:
    """Allow access only to main_admin or the delegated OIDC admin."""
    if current_user.role not in {"main_admin", "admin"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required.",
        )
    return current_user


async def require_main_admin(current_user: User = Depends(get_current_user)) -> User:
    """Allow access strictly to the primary main_admin account."""
    if current_user.role != "main_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the main admin can perform this action.",
        )
    return current_user

"""Authentication, user profile, and Personal Access Token (PAT) schemas."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str | None = None
    display_name: str | None = None
    role: str
    last_login_at: datetime | None = None
    created_at: datetime


class APITokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    scopes: list[str] = Field(default_factory=lambda: ["feeds:read", "feeds:write", "mcp"])
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class APITokenRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    scopes: list[str]
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    created_at: datetime


class APITokenCreateResponse(APITokenRead):
    """Returned once upon PAT creation; the raw `token` cannot be retrieved again."""

    token: str


class MobileOIDCExchangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1)
    code_verifier: str = Field(min_length=43, max_length=128)
    redirect_uri: str = Field(min_length=1, max_length=512)
    nonce: str | None = Field(default=None, max_length=256)


class MobileRefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(min_length=1)


class MobileTokenPairResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserRead


class AdminLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=255)
    password: SecretStr = Field(min_length=1, max_length=512)


class AdminUserRead(BaseModel):
    id: UUID
    oidc_issuer: str
    email: str | None = None
    display_name: str | None = None
    role: str
    has_logged_in: bool
    last_login_at: datetime | None = None
    created_at: datetime


class AdminUserListResponse(BaseModel):
    users: list[AdminUserRead]
    delegated_admin_id: UUID | None = None
    max_delegated_admins: int = 1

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
    ai_managed_by_admin: bool = False
    ai_group_id: UUID | None = None
    ai_group_name: str | None = None
    effective_ai_label: str | None = None
    effective_tagging_method: str = "yake"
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
    ai_managed_by_admin: bool = False
    ai_group_id: UUID | None = None
    ai_group_name: str | None = None
    has_logged_in: bool
    last_login_at: datetime | None = None
    created_at: datetime


class AdminUserAIManagementUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ai_managed_by_admin: bool | None = None
    ai_group_id: UUID | None = None


class AdminUserListResponse(BaseModel):
    users: list[AdminUserRead]
    delegated_admin_id: UUID | None = None
    max_delegated_admins: int = 1


class JobQueueSummary(BaseModel):
    pending: int = 0
    generating: int = 0
    completed: int = 0
    failed: int = 0


class FeedHealthItem(BaseModel):
    id: UUID
    url: str
    title: str | None = None
    subscriber_count: int = 0
    entry_count: int = 0
    failure_count: int = 0
    last_fetched_at: datetime | None = None
    next_fetch_at: datetime
    is_due: bool


class AdminDiagnosticsResponse(BaseModel):
    database_dialect: str
    total_users: int
    total_feeds: int
    total_entries: int
    failing_feeds_count: int
    due_feeds_count: int
    snapshots: JobQueueSummary
    archives: JobQueueSummary
    feeds: list[FeedHealthItem]

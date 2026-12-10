"""Strict Pydantic v2 schemas for BYOK AI configs, Smart Dashboards, Snapshots, and Chat."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from croniter import croniter
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,
    field_validator,
    model_validator,
)

# ---------------------------------------------------------------------------
# BYOK User AI Provider Configurations
# ---------------------------------------------------------------------------


class AIConfigCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, max_length=64)
    model_name: str = Field(min_length=1, max_length=128)
    base_url: HttpUrl | None = None
    api_key: SecretStr | None = None


class AIConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str | None = Field(default=None, min_length=1, max_length=64)
    model_name: str | None = Field(default=None, min_length=1, max_length=128)
    base_url: HttpUrl | None = None
    api_key: SecretStr | None = None


class AIConfigRead(BaseModel):
    """Public representation of a user's AI config — never exposes API keys."""

    id: UUID
    provider: str
    model_name: str
    base_url: str | None = None
    has_api_key: bool
    created_at: datetime
    updated_at: datetime


class AIConfigTestResponse(BaseModel):
    """Result of testing connectivity to a configured BYOK LLM provider."""

    ok: bool
    model: str
    latency_ms: int
    error: str | None = None


class UserTaggingSettingsRead(BaseModel):
    managed_by_admin: bool
    tagging_method: Literal["default", "yake", "ai"]
    tagging_ai_config_id: UUID | None = None
    tagging_model_override: str | None = None
    tagging_max_tags: int
    effective_method: str


class UserTaggingSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tagging_method: Literal["default", "yake", "ai"] | None = None
    tagging_ai_config_id: UUID | None = None
    tagging_model_override: str | None = Field(default=None, max_length=128)
    tagging_max_tags: int | None = Field(default=None, ge=1, le=10)


class RetagResponse(BaseModel):
    tagged_count: int


# ---------------------------------------------------------------------------
# Admin Global AI Providers, Groups & System Tagging Governance
# ---------------------------------------------------------------------------


class GlobalAIConfigCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    provider: str = Field(min_length=1, max_length=64)
    model_name: str = Field(min_length=1, max_length=128)
    base_url: HttpUrl | None = None
    api_key: SecretStr | None = None
    is_default: bool = False


class GlobalAIConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    provider: str | None = Field(default=None, min_length=1, max_length=64)
    model_name: str | None = Field(default=None, min_length=1, max_length=128)
    base_url: HttpUrl | None = None
    api_key: SecretStr | None = None
    is_default: bool | None = None


class GlobalAIConfigRead(BaseModel):
    id: UUID
    name: str
    provider: str
    model_name: str
    base_url: str | None = None
    has_api_key: bool
    is_default: bool
    created_at: datetime
    updated_at: datetime


class AIGroupCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=1000)
    ai_config_id: UUID | None = None
    tagging_method: Literal["inherit", "yake", "ai"] = "inherit"
    tagging_ai_config_id: UUID | None = None
    tagging_model_override: str | None = Field(default=None, max_length=128)


class AIGroupUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=1000)
    ai_config_id: UUID | None = None
    tagging_method: Literal["inherit", "yake", "ai"] | None = None
    tagging_ai_config_id: UUID | None = None
    tagging_model_override: str | None = Field(default=None, max_length=128)


class AIGroupRead(BaseModel):
    id: UUID
    name: str
    description: str | None = None
    ai_config_id: UUID | None = None
    tagging_method: str
    tagging_ai_config_id: UUID | None = None
    tagging_model_override: str | None = None
    member_count: int = 0
    created_at: datetime
    updated_at: datetime


class SystemAISettingsRead(BaseModel):
    default_global_ai_config_id: UUID | None = None
    tagging_method: Literal["yake", "ai"]
    tagging_ai_config_id: UUID | None = None
    tagging_model_override: str | None = None
    tagging_max_tags: int
    updated_at: datetime


class SystemAISettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_global_ai_config_id: UUID | None = None
    tagging_method: Literal["yake", "ai"] | None = None
    tagging_ai_config_id: UUID | None = None
    tagging_model_override: str | None = Field(default=None, max_length=128)
    tagging_max_tags: int | None = Field(default=None, ge=1, le=10)


class GlobalRetagRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=50, ge=1, le=200)
    only_untagged: bool = False


# ---------------------------------------------------------------------------
# Structured LLM Dashboard Digest Output (docs/SPEC.md Section 6)
# ---------------------------------------------------------------------------


class DigestCitation(BaseModel):
    entry_id: UUID
    title: str
    url: str | None = None


class DigestSection(BaseModel):
    heading: str = Field(min_length=1, max_length=256)
    summary: str = Field(min_length=1)
    citation_entry_ids: list[UUID] = Field(default_factory=list)


class DashboardDigest(BaseModel):
    """Structured AI digest rendered natively by Web and Flutter clients."""

    headline: str = Field(min_length=1, max_length=512)
    sections: list[DigestSection] = Field(default_factory=list)
    key_takeaways: list[str] = Field(default_factory=list)
    citations: list[DigestCitation] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Smart Dashboards & Historical Snapshots
# ---------------------------------------------------------------------------


class DashboardCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=255)
    prompt: str = Field(min_length=1, max_length=8000)
    feed_ids: list[UUID] | None = None
    timeframe_days: int = Field(default=7, ge=1, le=90)
    auto_schedule_enabled: bool = False
    schedule_cron: str | None = Field(default=None, max_length=128)
    max_archived_snapshots: int | None = Field(default=None, ge=1, le=365)

    @field_validator("schedule_cron")
    @classmethod
    def _validate_cron(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not croniter.is_valid(cleaned):
            raise ValueError(f"Invalid cron expression: {cleaned!r}")
        return cleaned

    @model_validator(mode="after")
    def _check_schedule_requirements(self) -> DashboardCreate:
        if self.auto_schedule_enabled and not self.schedule_cron:
            raise ValueError("schedule_cron is required when auto_schedule_enabled is true.")
        return self


class DashboardUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=255)
    prompt: str | None = Field(default=None, min_length=1, max_length=8000)
    feed_ids: list[UUID] | None = None
    timeframe_days: int | None = Field(default=None, ge=1, le=90)
    auto_schedule_enabled: bool | None = None
    schedule_cron: str | None = Field(default=None, max_length=128)
    max_archived_snapshots: int | None = Field(default=None, ge=1, le=365)

    @field_validator("schedule_cron")
    @classmethod
    def _validate_cron(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not croniter.is_valid(cleaned):
            raise ValueError(f"Invalid cron expression: {cleaned!r}")
        return cleaned


class DashboardRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    prompt: str
    feed_ids: list[str] | None = None
    timeframe_days: int
    auto_schedule_enabled: bool
    schedule_cron: str | None = None
    max_archived_snapshots: int | None = None
    created_at: datetime
    updated_at: datetime


class DashboardSnapshotRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    dashboard_id: UUID
    period_start: datetime
    period_end: datetime
    trigger_type: str
    status: str
    content_json: dict[str, Any] | None = None
    source_entry_ids: list[str] | None = None
    model_used: str | None = None
    token_usage: dict[str, Any] | None = None
    created_at: datetime


class DashboardRefreshResponse(BaseModel):
    snapshot_id: UUID
    status: str
    stream_url: str


class AdhocDigestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str = Field(min_length=1, max_length=500)
    timeframe_days: int = Field(default=7, ge=1, le=90)
    feed_ids: list[UUID] | None = None


class AdhocDigestResponse(BaseModel):
    topic: str
    timeframe_days: int
    model_used: str
    source_count: int
    digest: DashboardDigest
    token_usage: dict[str, int] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Interactive Agent Chat
# ---------------------------------------------------------------------------


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)


class ChatStreamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=20)
    feed_ids: list[UUID] | None = None
    tags: list[str] | None = Field(default=None, max_length=10)
    timeframe_days: int = Field(default=14, ge=1, le=90)
    ai_config_id: UUID | None = None

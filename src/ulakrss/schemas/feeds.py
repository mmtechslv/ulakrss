"""Feed, Subscription, Entry, and EntryState Pydantic schemas."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class FeedRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    url: str
    title: str | None = None
    site_url: str | None = None
    last_fetched_at: datetime | None = None
    failure_count: int


class SubscriptionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: HttpUrl
    custom_title: str | None = Field(default=None, max_length=512)
    category: str | None = Field(default=None, max_length=128)
    auto_archive_enabled: bool = False


class SubscriptionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    custom_title: str | None = Field(default=None, max_length=512)
    category: str | None = Field(default=None, max_length=128)
    auto_archive_enabled: bool | None = None


class SubscriptionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    feed_id: UUID
    custom_title: str | None = None
    category: str | None = None
    auto_archive_enabled: bool
    created_at: datetime
    feed: FeedRead


class EntryStateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_read: bool | None = None
    is_starred: bool | None = None


class EntryStateRead(BaseModel):
    entry_id: UUID
    is_read: bool
    is_starred: bool
    updated_at: datetime


class EntryRead(BaseModel):
    id: UUID
    feed_id: UUID
    feed_title: str | None = None
    guid: str
    title: str
    url: str | None = None
    author: str | None = None
    content_html: str
    content_text: str
    tags: list[str] = Field(default_factory=list)
    published_at: datetime
    created_at: datetime
    is_read: bool = False
    is_starred: bool = False


class TagCountRead(BaseModel):
    tag: str
    count: int


class BulkMarkReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feed_id: UUID | None = None
    category: str | None = Field(default=None, max_length=128)
    before: datetime | None = None


class BulkMarkReadResponse(BaseModel):
    updated_count: int


class FeedDiscoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: HttpUrl


class DiscoveredFeedRead(BaseModel):
    url: str
    title: str | None = None
    content_type: str | None = None


class OPMLImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opml_xml: str = Field(min_length=1)


class OPMLImportResponse(BaseModel):
    imported: int
    skipped_existing: int
    rejected_ssrf: int
    errors: list[str] = Field(default_factory=list)


class EntryArchiveRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    entry_id: UUID
    format: str
    storage_backend: str
    storage_key: str | None = None
    file_size_bytes: int | None = None
    status: str
    created_at: datetime


class FeedRefreshResponse(BaseModel):
    feed_id: UUID
    status: str
    new_entries: int = 0
    http_status: int | None = None
    error: str | None = None


class EntryStatsRead(BaseModel):
    total_unread: int
    total_starred: int
    unread_by_feed: dict[str, int] = Field(default_factory=dict)
    unread_by_category: dict[str, int] = Field(default_factory=dict)

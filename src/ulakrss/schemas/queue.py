"""Pydantic schemas for the user-scoped background action queue."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

QueueItemKind = Literal["dashboard_digest", "pdf_archive"]
QueueItemStatus = Literal["pending", "generating", "completed", "failed", "cancelled"]


class QueueItemRead(BaseModel):
    """Unified representation of a queued/running/recent background job."""

    id: UUID
    kind: QueueItemKind
    title: str
    subtitle: str | None = None
    status: QueueItemStatus
    target_id: UUID
    model_used: str | None = None
    error: str | None = None
    created_at: datetime
    cancellable: bool


class QueueListResponse(BaseModel):
    """User-scoped queue listing with active job counter."""

    active_count: int
    items: list[QueueItemRead]

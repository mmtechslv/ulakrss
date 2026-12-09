"""Shared Pydantic schemas and cursor pagination helpers."""

from __future__ import annotations

import base64
import json
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    version: str
    database_dialect: str


class LivenessResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    version: str


class CursorPage[T](BaseModel):
    """Cursor-paginated response envelope suitable for infinite scrolling on mobile/web."""

    items: list[T]
    next_cursor: str | None = None
    has_more: bool = False


def encode_entry_cursor(published_at: datetime, entry_id: UUID) -> str:
    """Encode an opaque cursor for (published_at DESC, id DESC) keyset pagination."""
    payload = {"p": published_at.isoformat(), "i": str(entry_id)}
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_entry_cursor(cursor: str) -> tuple[datetime, UUID]:
    """Decode an entry pagination cursor into (published_at, entry_id)."""
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        return datetime.fromisoformat(data["p"]), UUID(data["i"])
    except Exception as exc:
        raise ValueError("Invalid pagination cursor.") from exc

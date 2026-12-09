"""RSS and Atom feed parsing, normalization, and server-side HTML sanitization."""

from __future__ import annotations

import calendar
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from time import struct_time
from typing import Any

import feedparser

from ulakrss.core.sanitizer import sanitize_and_extract


@dataclass(frozen=True, slots=True)
class ParsedEntry:
    guid: str
    title: str
    url: str | None
    author: str | None
    content_html: str
    content_text: str
    published_at: datetime


@dataclass(frozen=True, slots=True)
class ParsedFeed:
    title: str | None
    site_url: str | None
    entries: list[ParsedEntry]


def _struct_time_to_utc(value: struct_time | None, *, fallback: datetime) -> datetime:
    if value is None:
        return fallback
    try:
        timestamp = calendar.timegm(value)
        return datetime.fromtimestamp(timestamp, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return fallback


def _extract_raw_html(raw_entry: Any) -> str:
    content_list = raw_entry.get("content")
    if isinstance(content_list, list) and content_list:
        for item in content_list:
            if isinstance(item, dict) and item.get("value"):
                return str(item["value"])
    summary = raw_entry.get("summary") or raw_entry.get("description")
    if summary:
        return str(summary)
    return ""


def _compute_guid(raw_entry: Any, *, title: str, url: str | None, published_at: datetime) -> str:
    candidate = raw_entry.get("id") or raw_entry.get("guid") or url
    if candidate:
        return str(candidate).strip()[:1024]
    digest = hashlib.sha256(f"{title}|{published_at.isoformat()}".encode()).hexdigest()
    return f"sha256:{digest}"


def parse_feed_document(payload: bytes | str, *, now: datetime | None = None) -> ParsedFeed:
    """Parse an RSS/Atom document and sanitize all untrusted entry HTML."""
    reference_now = now or datetime.now(UTC)
    parsed = feedparser.parse(payload)

    feed_meta = parsed.get("feed") or {}
    feed_title = (feed_meta.get("title") or "").strip() or None
    site_url = (feed_meta.get("link") or "").strip() or None

    entries: list[ParsedEntry] = []
    seen_guids: set[str] = set()

    for raw_entry in parsed.get("entries", []):
        title = (raw_entry.get("title") or "").strip() or "(Untitled)"
        url = (raw_entry.get("link") or "").strip() or None
        author = (raw_entry.get("author") or "").strip() or None
        published_at = _struct_time_to_utc(
            raw_entry.get("published_parsed") or raw_entry.get("updated_parsed"),
            fallback=reference_now,
        )
        guid = _compute_guid(raw_entry, title=title, url=url, published_at=published_at)
        if guid in seen_guids:
            continue
        seen_guids.add(guid)

        raw_html = _extract_raw_html(raw_entry)
        content_html, content_text = sanitize_and_extract(raw_html)

        entries.append(
            ParsedEntry(
                guid=guid,
                title=title[:1024],
                url=url[:2048] if url else None,
                author=author[:255] if author else None,
                content_html=content_html,
                content_text=content_text,
                published_at=published_at,
            )
        )

    return ParsedFeed(
        title=feed_title[:512] if feed_title else None,
        site_url=site_url[:2048] if site_url else None,
        entries=entries,
    )

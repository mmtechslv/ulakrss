"""OPML 2.0 import and export utilities with XXE-safe XML parsing."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from xml.sax.saxutils import escape

from ulakrss.db.models import Subscription


class OPMLParseError(ValueError):
    """Raised when an OPML document is malformed or contains disallowed XML constructs."""


@dataclass(frozen=True, slots=True)
class OPMLFeedItem:
    url: str
    title: str | None = None
    category: str | None = None


def parse_opml(xml_content: str | bytes) -> list[OPMLFeedItem]:
    """Parse an OPML XML document into a flat deduplicated list of feed items."""
    text = (
        xml_content.decode("utf-8", errors="replace")
        if isinstance(xml_content, bytes)
        else xml_content
    )
    stripped = text.strip()
    if not stripped:
        raise OPMLParseError("OPML document is empty.")

    # Reject DTD / ENTITY declarations to prevent XXE and billion-laughs attacks.
    upper_head = stripped[:4096].upper()
    if "<!DOCTYPE" in upper_head or "<!ENTITY" in upper_head:
        raise OPMLParseError("XML DTD and ENTITY declarations are not allowed in OPML.")

    try:
        root = ET.fromstring(stripped)
    except ET.ParseError as exc:
        raise OPMLParseError(f"Malformed OPML XML: {exc}") from exc

    body = root.find("body")
    if body is None:
        raise OPMLParseError("OPML document is missing a <body> element.")

    items: list[OPMLFeedItem] = []
    seen_urls: set[str] = set()

    def _walk(node: ET.Element, current_category: str | None) -> None:
        for outline in node.findall("outline"):
            xml_url = (outline.attrib.get("xmlUrl") or outline.attrib.get("xmlurl") or "").strip()
            raw_label = outline.attrib.get("title") or outline.attrib.get("text") or ""
            label = raw_label.strip() or None
            if xml_url:
                if xml_url not in seen_urls:
                    seen_urls.add(xml_url)
                    items.append(
                        OPMLFeedItem(
                            url=xml_url,
                            title=label[:512] if label else None,
                            category=current_category[:128] if current_category else None,
                        )
                    )
            else:
                next_category = label or current_category
                _walk(outline, next_category)

    _walk(body, None)
    return items


def export_opml(
    subscriptions: list[Subscription],
    *,
    title: str = "UlakRSS Subscriptions",
) -> str:
    """Serialize a user's subscriptions into a standards-compliant OPML 2.0 XML document."""
    grouped: dict[str | None, list[Subscription]] = defaultdict(list)
    for sub in subscriptions:
        grouped[sub.category].append(sub)

    now_rfc = datetime.now(UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<opml version="2.0">',
        "  <head>",
        f"    <title>{escape(title)}</title>",
        f"    <dateCreated>{now_rfc}</dateCreated>",
        "  </head>",
        "  <body>",
    ]

    def _outline_line(sub: Subscription, indent: str) -> str:
        feed_title = sub.custom_title or sub.feed.title or sub.feed.url
        attrs = [
            'type="rss"',
            f'text="{escape(feed_title, {chr(34): "&quot;"})}"',
            f'title="{escape(feed_title, {chr(34): "&quot;"})}"',
            f'xmlUrl="{escape(sub.feed.url, {chr(34): "&quot;"})}"',
        ]
        if sub.feed.site_url:
            attrs.append(f'htmlUrl="{escape(sub.feed.site_url, {chr(34): "&quot;"})}"')
        return f"{indent}<outline {' '.join(attrs)} />"

    # Uncategorized feeds first
    for sub in grouped.pop(None, []):
        lines.append(_outline_line(sub, "    "))

    # Categorized folders sorted alphabetically
    for category in sorted(grouped.keys(), key=lambda c: (c or "").lower()):
        cat_label = escape(category or "", {'"': "&quot;"})
        lines.append(f'    <outline text="{cat_label}" title="{cat_label}">')
        for sub in grouped[category]:
            lines.append(_outline_line(sub, "      "))
        lines.append("    </outline>")

    lines.extend(["  </body>", "</opml>"])
    return "\n".join(lines) + "\n"

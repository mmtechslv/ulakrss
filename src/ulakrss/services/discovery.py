"""SSRF-safe RSS/Atom feed auto-discovery from website URLs."""

from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx

from ulakrss.config import Settings, get_settings
from ulakrss.core.ssrf import ResolverFn, safe_fetch, validate_url

FEED_MIME_TYPES = frozenset(
    {
        "application/rss+xml",
        "application/atom+xml",
        "application/xml",
        "text/xml",
    }
)


@dataclass(frozen=True, slots=True)
class DiscoveredFeed:
    url: str
    title: str | None = None
    content_type: str | None = None


class _FeedLinkParser(HTMLParser):
    """Extract <link rel="alternate" type="application/rss+xml|atom+xml"> elements."""

    def __init__(self, base_url: str) -> None:
        super().__init__()
        self._base_url = base_url
        self.feeds: list[DiscoveredFeed] = []
        self._seen: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "link":
            return
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
        rels = {part.lower() for part in attr_map.get("rel", "").split()}
        if "alternate" not in rels:
            return

        mime = attr_map.get("type", "").split(";", 1)[0].strip().lower()
        if mime not in {"application/rss+xml", "application/atom+xml"}:
            return

        href = attr_map.get("href", "")
        if not href:
            return

        resolved = urljoin(self._base_url, href)
        if resolved in self._seen:
            return
        self._seen.add(resolved)
        self.feeds.append(
            DiscoveredFeed(
                url=resolved,
                title=attr_map.get("title") or None,
                content_type=mime,
            )
        )


def extract_feed_links_from_html(html: str, *, base_url: str) -> list[DiscoveredFeed]:
    """Parse HTML and return deduplicated RSS/Atom alternate feed links."""
    parser = _FeedLinkParser(base_url=base_url)
    parser.feed(html)
    parser.close()
    return parser.feeds


async def discover_feeds_from_url(
    url: str,
    *,
    settings: Settings | None = None,
    client: httpx.AsyncClient | None = None,
    resolver: ResolverFn | None = None,
) -> list[DiscoveredFeed]:
    """Fetch a webpage or feed URL safely (SSRF-checked) and return discovered feeds."""
    cfg = settings or get_settings()
    response = await safe_fetch(
        url,
        headers={
            "User-Agent": cfg.http_user_agent,
            "Accept": (
                "text/html, application/xhtml+xml, "
                "application/rss+xml, application/atom+xml;q=0.9, */*;q=0.8"
            ),
        },
        timeout_seconds=cfg.http_timeout_seconds,
        max_redirects=cfg.http_max_redirects,
        max_bytes=cfg.http_max_response_bytes,
        client=client,
        resolver=resolver,
    )
    response.raise_for_status()

    final_url = str(response.request.url) if response.request else url
    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    body_prefix = response.content[:512].lstrip()

    is_feed_doc = (
        content_type in FEED_MIME_TYPES
        or body_prefix.startswith((b"<rss", b"<feed", b"<?xml"))
    ) and (
        b"<rss" in body_prefix
        or b"<feed" in body_prefix
        or content_type in {"application/rss+xml", "application/atom+xml"}
    )
    if is_feed_doc:
        return [DiscoveredFeed(url=final_url, title=None, content_type=content_type or None)]

    candidates = extract_feed_links_from_html(response.text, base_url=final_url)
    safe_candidates: list[DiscoveredFeed] = []
    for candidate in candidates:
        try:
            await validate_url(candidate.url, resolver=resolver)
        except ValueError:
            continue
        safe_candidates.append(candidate)

    return safe_candidates

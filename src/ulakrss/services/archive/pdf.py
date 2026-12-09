"""SSRF-safe WeasyPrint PDF renderer with file:// disabled and per-hop IP validation."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from html import escape
from typing import Any, Protocol
from urllib.parse import urljoin, urlsplit

import httpx

from ulakrss.config import Settings, get_settings
from ulakrss.core.ssrf import (
    _PINNED_IPS_VAR,
    REDIRECT_STATUS_CODES,
    ResponseTooLargeError,
    SSRFBlockedError,
    SSRFSyncHTTPTransport,
    SyncResolverFn,
    _normalize_host,
    validate_url_sync,
)
from ulakrss.db.models import Entry

SyncValidator = Callable[[str], list[str]]


class PDFRenderError(RuntimeError):
    """Raised when WeasyPrint PDF rendering fails or native system libs are missing."""


class PDFRenderer(Protocol):
    """Protocol for rendering an RSS Entry to PDF bytes."""

    async def render_entry_pdf(self, entry: Entry) -> bytes: ...


def build_ssrf_safe_url_fetcher(
    *,
    timeout_seconds: float = 15.0,
    max_redirects: int = 5,
    max_bytes: int = 10 * 1024 * 1024,
    user_agent: str = "UlakRSS/0.1",
    client: httpx.Client | None = None,
    validator: SyncValidator = validate_url_sync,
    resolver: SyncResolverFn | None = None,
) -> Callable[..., dict[str, Any]]:
    """Build a WeasyPrint-compatible url_fetcher with IP-pinned outbound transport."""

    def _fetcher(
        url: str,
        timeout: int = 10,
        ssl_context: Any = None,
        http_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        del ssl_context  # Handled by httpx TLS verification
        current_url = url.strip()
        effective_timeout = min(float(timeout), timeout_seconds)
        headers = {"User-Agent": user_agent}
        if http_headers:
            headers.update(http_headers)

        owns_client = client is None
        http_client = client or httpx.Client(
            timeout=httpx.Timeout(effective_timeout),
            follow_redirects=False,
            transport=SSRFSyncHTTPTransport(resolver=resolver),
        )

        try:
            for _hop in range(max_redirects + 1):
                # Explicitly blocks file://, non-http(s), loopback, RFC1918, CGNAT, metadata IPs.
                validated_ips = (
                    validate_url_sync(current_url, resolver=resolver)
                    if resolver is not None and validator is validate_url_sync
                    else validator(current_url)
                )
                parsed = urlsplit(current_url)
                scheme = parsed.scheme.lower()
                port = parsed.port or (443 if scheme == "https" else 80)
                key = (_normalize_host(parsed.hostname or ""), port)

                token = _PINNED_IPS_VAR.set({key: validated_ips})
                try:
                    with http_client.stream(
                        "GET",
                        current_url,
                        headers=headers,
                        follow_redirects=False,
                    ) as response:
                        if response.status_code in REDIRECT_STATUS_CODES:
                            location = response.headers.get("location")
                            if not location:
                                break
                            current_url = urljoin(current_url, location)
                            continue

                        response.raise_for_status()
                        chunks: list[bytes] = []
                        total = 0
                        for chunk in response.iter_bytes():
                            total += len(chunk)
                            if total > max_bytes:
                                raise ResponseTooLargeError(
                                    f"Archive subresource {current_url!r} "
                                    f"exceeded {max_bytes} bytes."
                                )
                            chunks.append(chunk)

                        content_type = response.headers.get(
                            "content-type", "application/octet-stream"
                        )
                        mime_type = content_type.split(";", 1)[0].strip().lower()
                        return {
                            "string": b"".join(chunks),
                            "mime_type": mime_type or "application/octet-stream",
                            "encoding": response.encoding,
                            "redirected_url": str(response.request.url),
                        }
                finally:
                    _PINNED_IPS_VAR.reset(token)

            raise SSRFBlockedError(f"Too many redirects (>{max_redirects}) fetching {url!r}.")
        finally:
            if owns_client:
                http_client.close()

    return _fetcher


def build_entry_archive_html(entry: Entry) -> str:
    """Render a clean, self-contained HTML document from a sanitized RSS Entry."""
    title = escape(entry.title or "(Untitled)")
    author = escape(entry.author) if entry.author else "Unknown author"
    published = escape(entry.published_at.strftime("%Y-%m-%d %H:%M UTC"))
    source_link = (
        f'<p class="meta">Source: <a href="{escape(entry.url, quote=True)}">'
        f"{escape(entry.url)}</a></p>"
        if entry.url
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{title}</title>
  <style>
    @page {{ margin: 18mm; }}
    body {{ font-family: sans-serif; line-height: 1.55; color: #1a1a1a; font-size: 11pt; }}
    h1 {{ font-size: 18pt; margin-bottom: 6pt; line-height: 1.25; }}
    .meta {{ color: #555; font-size: 9pt; margin: 2pt 0 12pt 0; }}
    article img {{ max-width: 100%; height: auto; }}
    pre, code {{ font-family: monospace; background: #f4f4f4; padding: 2pt 4pt; }}
    blockquote {{ border-left: 3pt solid #ccc; margin-left: 0; padding-left: 10pt; color: #444; }}
  </style>
</head>
<body>
  <header>
    <h1>{title}</h1>
    <p class="meta">By {author} &middot; {published}</p>
    {source_link}
  </header>
  <hr>
  <article>
    {entry.content_html or escape(entry.content_text or "")}
  </article>
</body>
</html>
"""


class WeasyPrintRenderer:
    """WeasyPrint (>=70.0) PDF renderer enforced with an SSRF-safe url_fetcher."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()

    async def render_entry_pdf(self, entry: Entry) -> bytes:
        fetcher = build_ssrf_safe_url_fetcher(
            timeout_seconds=self._settings.http_timeout_seconds,
            max_redirects=self._settings.http_max_redirects,
            max_bytes=self._settings.http_max_response_bytes,
            user_agent=self._settings.http_user_agent,
        )

        def _render_sync() -> bytes:
            try:
                import weasyprint
            except (ImportError, OSError) as exc:
                raise PDFRenderError(
                    f"WeasyPrint native libraries are unavailable on this host: {exc}"
                ) from exc

            # Attempt to fetch and render the live article URL via SSRF-safe fetcher;
            # fall back to the sanitized RSS HTML document if live fetch is unavailable.
            if entry.url:
                try:
                    fetched = fetcher(entry.url)
                    if fetched.get("mime_type") in {"text/html", "application/xhtml+xml"}:
                        doc = weasyprint.HTML(
                            string=fetched["string"],
                            base_url=fetched["redirected_url"],
                            url_fetcher=fetcher,
                        )
                        return bytes(doc.write_pdf())
                except (SSRFBlockedError, ResponseTooLargeError, httpx.HTTPError):
                    pass

            html_doc = build_entry_archive_html(entry)
            base_url = (
                entry.url
                if entry.url and entry.url.startswith(("http://", "https://"))
                else None
            )
            doc = weasyprint.HTML(
                string=html_doc,
                base_url=base_url,
                url_fetcher=fetcher,
            )
            return bytes(doc.write_pdf())

        return await asyncio.to_thread(_render_sync)

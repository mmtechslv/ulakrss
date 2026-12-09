"""Server-side HTML sanitization via nh3 and plain-text extraction for FTS/LLM."""

from __future__ import annotations

import re
from html import escape, unescape
from html.parser import HTMLParser

import nh3

ALLOWED_TAGS: set[str] = {
    "a",
    "abbr",
    "b",
    "blockquote",
    "br",
    "code",
    "dd",
    "del",
    "div",
    "dl",
    "dt",
    "em",
    "figcaption",
    "figure",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "i",
    "img",
    "li",
    "ol",
    "p",
    "pre",
    "q",
    "s",
    "small",
    "span",
    "strong",
    "sub",
    "sup",
    "table",
    "tbody",
    "td",
    "tfoot",
    "th",
    "thead",
    "time",
    "tr",
    "u",
    "ul",
}

ALLOWED_ATTRIBUTES: dict[str, set[str]] = {
    "a": {"href", "title"},
    "abbr": {"title"},
    "img": {"src", "alt", "title", "width", "height"},
    "ol": {"start"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan"},
    "time": {"datetime"},
}

ALLOWED_URL_SCHEMES: set[str] = {"http", "https", "mailto"}

VOID_ELEMENTS = frozenset({"br", "hr", "img"})
BLOCK_ELEMENTS = frozenset(
    {
        "p",
        "div",
        "br",
        "hr",
        "li",
        "ul",
        "ol",
        "blockquote",
        "pre",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "tr",
        "td",
        "th",
        "figcaption",
        "figure",
        "dt",
        "dd",
    }
)

_DIM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:px)?\s*$", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_NEWLINES_RE = re.compile(r"\n{3,}")


def _parse_pixel_dim(raw: str | None) -> float | None:
    if raw is None:
        return None
    match = _DIM_RE.match(raw)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _is_tracking_pixel(attrs: list[tuple[str, str | None]]) -> bool:
    attr_map = {k.lower(): v for k, v in attrs}
    width = _parse_pixel_dim(attr_map.get("width"))
    height = _parse_pixel_dim(attr_map.get("height"))

    if width is not None and width <= 1:
        return True
    if height is not None and height <= 1:
        return True

    src = (attr_map.get("src") or "").lower()
    return not src


class _TrackingPixelStripper(HTMLParser):
    """Strip 1x1 / zero-dimension tracking <img> elements after nh3 sanitization."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "img" and _is_tracking_pixel(attrs):
            return
        self._parts.append(self._format_tag(tag, attrs, self_closing=False))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "img" and _is_tracking_pixel(attrs):
            return
        self._parts.append(self._format_tag(tag, attrs, self_closing=True))

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID_ELEMENTS:
            return
        self._parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        self._parts.append(data)

    def handle_entityref(self, name: str) -> None:
        self._parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._parts.append(f"&#{name};")

    @staticmethod
    def _format_tag(
        tag: str, attrs: list[tuple[str, str | None]], *, self_closing: bool
    ) -> str:
        rendered_attrs: list[str] = []
        for name, value in attrs:
            if value is None:
                rendered_attrs.append(name)
            else:
                rendered_attrs.append(f'{name}="{escape(value, quote=True)}"')
        attr_str = f" {' '.join(rendered_attrs)}" if rendered_attrs else ""
        closing = " /" if self_closing and tag not in VOID_ELEMENTS else ""
        return f"<{tag}{attr_str}{closing}>"

    def get_html(self) -> str:
        return "".join(self._parts)


class _PlainTextExtractor(HTMLParser):
    """Convert sanitized HTML to clean plain text for FTS indexing and LLM context."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in BLOCK_ELEMENTS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in BLOCK_ELEMENTS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if data:
            self._chunks.append(data)

    def get_text(self) -> str:
        raw = unescape("".join(self._chunks))
        lines = [_WHITESPACE_RE.sub(" ", line).strip() for line in raw.splitlines()]
        joined = "\n".join(line for line in lines if line)
        return _NEWLINES_RE.sub("\n\n", joined).strip()


def sanitize_html(raw_html: str | None) -> str:
    """Sanitize untrusted RSS/Atom HTML via nh3 and remove tracking pixels."""
    if not raw_html:
        return ""

    cleaned = nh3.clean(
        raw_html,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        url_schemes=ALLOWED_URL_SCHEMES,
        link_rel="noopener noreferrer",
        strip_comments=True,
    )

    stripper = _TrackingPixelStripper()
    stripper.feed(cleaned)
    stripper.close()
    return stripper.get_html().strip()


def html_to_plain_text(html_content: str | None) -> str:
    """Extract readable plain text from HTML (sanitizes first if raw)."""
    if not html_content:
        return ""
    extractor = _PlainTextExtractor()
    extractor.feed(html_content)
    extractor.close()
    return extractor.get_text()


def sanitize_and_extract(raw_html: str | None) -> tuple[str, str]:
    """Return (sanitized_html, plain_text) from raw untrusted HTML."""
    sanitized = sanitize_html(raw_html)
    return sanitized, html_to_plain_text(sanitized)

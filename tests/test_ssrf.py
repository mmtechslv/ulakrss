"""Tests for SSRF protection across schemes, private/metadata IPs, and redirect hops."""

from __future__ import annotations

import httpx
import pytest

from ulakrss.core.ssrf import ResponseTooLargeError, SSRFBlockedError, safe_fetch, validate_url


@pytest.mark.parametrize(
    "blocked_url",
    [
        "file:///etc/passwd",
        "ftp://example.com/feed.xml",
        "gopher://127.0.0.1:70/",
        "javascript:alert(1)",
        "http://localhost/feed.xml",
        "http://sub.localhost/feed.xml",
        "http://printer.local/rss",
        "http://127.0.0.1/feed.xml",
        "http://127.0.0.53:8080/feed.xml",
        "http://[::1]/feed.xml",
        "http://[::ffff:127.0.0.1]/feed.xml",
        "http://10.0.0.1/feed.xml",
        "http://172.16.5.4/feed.xml",
        "http://192.168.1.10/feed.xml",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/internal",
        "http://user:pass@93.184.216.34/feed.xml",
        "http://0.0.0.0/feed.xml",
    ],
)
async def test_validate_url_blocks_disallowed_targets(blocked_url: str) -> None:
    with pytest.raises(SSRFBlockedError):
        await validate_url(blocked_url)


async def test_validate_url_blocks_dns_resolving_to_private_ip() -> None:
    async def evil_resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34", "169.254.169.254"]

    with pytest.raises(SSRFBlockedError, match="169.254.169.254"):
        await validate_url("https://rebind.example.com/rss", resolver=evil_resolver)


async def test_validate_url_allows_public_ip_and_hostname() -> None:
    async def public_resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    assert await validate_url("https://93.184.216.34/rss.xml") == ["93.184.216.34"]
    assert await validate_url("https://news.example.com/rss.xml", resolver=public_resolver) == [
        "93.184.216.34"
    ]


async def test_safe_fetch_blocks_redirect_to_metadata_service() -> None:
    async def resolver(host: str, _port: int) -> list[str]:
        if host == "public.example.com":
            return ["93.184.216.34"]
        return ["169.254.169.254"]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "public.example.com":
            return httpx.Response(
                302,
                headers={"Location": "http://169.254.169.254/latest/meta-data/"},
            )
        raise AssertionError("Should never send request to blocked redirect target")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SSRFBlockedError):
            await safe_fetch(
                "https://public.example.com/feed.xml",
                client=client,
                resolver=resolver,
            )


async def test_safe_fetch_follows_safe_redirect_and_enforces_max_bytes() -> None:
    async def resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"Location": "/new"})
        return httpx.Response(200, content=b"<rss>hello</rss>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resp = await safe_fetch(
            "https://public.example.com/old",
            client=client,
            resolver=resolver,
        )
        assert resp.status_code == 200
        assert resp.content == b"<rss>hello</rss>"

        with pytest.raises(ResponseTooLargeError):
            await safe_fetch(
                "https://public.example.com/new",
                client=client,
                resolver=resolver,
                max_bytes=5,
            )


async def test_safe_fetch_handles_brotli_and_gzip_without_double_decoding() -> None:
    import gzip

    import brotli

    raw_xml = b"<rss><channel><title>Compressed Feed</title></channel></rss>"

    async def resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/br":
            return httpx.Response(
                200,
                content=brotli.compress(raw_xml),
                headers={"Content-Encoding": "br", "Content-Type": "application/rss+xml"},
            )
        return httpx.Response(
            200,
            content=gzip.compress(raw_xml),
            headers={"Content-Encoding": "gzip", "Content-Type": "application/rss+xml"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        br_resp = await safe_fetch(
            "https://public.example.com/br",
            client=client,
            resolver=resolver,
        )
        assert br_resp.status_code == 200
        assert br_resp.content == raw_xml

        gz_resp = await safe_fetch(
            "https://public.example.com/gz",
            client=client,
            resolver=resolver,
        )
        assert gz_resp.status_code == 200
        assert gz_resp.content == raw_xml

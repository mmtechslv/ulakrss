"""Tests for Phase 3 PDF archiving: storage backends, SSRF url_fetcher, deduplication, & API."""

from __future__ import annotations

import io
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from botocore.exceptions import ClientError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import make_session_headers
from ulakrss.config import Settings
from ulakrss.core.ssrf import SSRFBlockedError
from ulakrss.db.models import Entry, EntryArchive, Feed, Subscription, User
from ulakrss.db.session import DatabaseManager
from ulakrss.services.archive.pdf import build_entry_archive_html, build_ssrf_safe_url_fetcher
from ulakrss.services.archive.storage import (
    FilesystemStorageBackend,
    S3StorageBackend,
    StorageError,
    StorageNotFoundError,
)
from ulakrss.services.poller import poll_feed
from ulakrss.worker import run_archive_cycle


class FakePDFRenderer:
    """Deterministic PDF renderer for testing archive pipeline without native Pango libs."""

    async def render_entry_pdf(self, entry: Entry) -> bytes:
        html = build_entry_archive_html(entry)
        assert entry.title in html
        return f"%PDF-1.4\n% {entry.id}\n%%EOF\n".encode()


class FakeS3Client:
    """In-memory mock of boto3 S3 client."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:
        del ContentType
        self.objects[(Bucket, Key)] = Body

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, object]:
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "Not found"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, object]:
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "404", "Message": "Not found"}}, "HeadObject")
        return {"ContentLength": len(self.objects[(Bucket, Key)])}

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        self.objects.pop((Bucket, Key), None)


async def test_filesystem_storage_backend_and_path_traversal_guard(tmp_path: Path) -> None:
    storage = FilesystemStorageBackend(tmp_path / "archives")
    size = await storage.put_bytes("feed-1/entry-1.pdf", b"%PDF-1.4 test")
    assert size == len(b"%PDF-1.4 test")
    assert await storage.exists("feed-1/entry-1.pdf") is True
    assert await storage.get_bytes("feed-1/entry-1.pdf") == b"%PDF-1.4 test"

    await storage.delete("feed-1/entry-1.pdf")
    assert await storage.exists("feed-1/entry-1.pdf") is False

    with pytest.raises(StorageNotFoundError):
        await storage.get_bytes("feed-1/missing.pdf")

    with pytest.raises(StorageError, match="escapes"):
        await storage.put_bytes("../../evil.pdf", b"nope")


async def test_s3_storage_backend_roundtrip() -> None:
    fake_s3 = FakeS3Client()
    storage = S3StorageBackend(bucket="ulakrss-archives", s3_client=fake_s3)

    size = await storage.put_bytes("f/e.pdf", b"%PDF-s3")
    assert size == 7
    assert await storage.exists("f/e.pdf") is True
    assert await storage.get_bytes("f/e.pdf") == b"%PDF-s3"

    await storage.delete("f/e.pdf")
    assert await storage.exists("f/e.pdf") is False
    with pytest.raises(StorageNotFoundError):
        await storage.get_bytes("f/e.pdf")


def test_weasyprint_ssrf_url_fetcher_blocks_file_private_and_metadata_redirects() -> None:
    def fake_validator(url: str) -> list[str]:
        if url.startswith("file://") or "127.0.0.1" in url or "169.254.169.254" in url:
            raise SSRFBlockedError(f"Blocked: {url}")
        return ["93.184.216.34"]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/redirect-evil":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/meta-data"})
        if request.url.path == "/redirect-ok":
            return httpx.Response(301, headers={"Location": "/article"})
        return httpx.Response(
            200,
            content=b"<html><body>Article</body></html>",
            headers={"Content-Type": "text/html; charset=utf-8"},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as sync_client:
        fetcher = build_ssrf_safe_url_fetcher(client=sync_client, validator=fake_validator)

        with pytest.raises(SSRFBlockedError):
            fetcher("file:///etc/passwd")

        with pytest.raises(SSRFBlockedError):
            fetcher("http://127.0.0.1/admin")

        with pytest.raises(SSRFBlockedError):
            fetcher("https://news.example.com/redirect-evil")

        result = fetcher("https://news.example.com/redirect-ok")
        assert result["mime_type"] == "text/html"
        assert b"Article" in result["string"]
        assert result["redirected_url"] == "https://news.example.com/article"


async def test_auto_archive_deduplication_worker_and_download_api(
    client: httpx.AsyncClient,
    test_settings: Settings,
    db_manager: DatabaseManager,
    db_session: AsyncSession,
    alice: User,
    bob: User,
) -> None:
    alice_headers = make_session_headers(test_settings, alice)
    bob_headers = make_session_headers(test_settings, bob)

    # Create a third unsubscribed user
    charlie = User(
        oidc_issuer="https://idp.example.com",
        oidc_sub="charlie-sub-003",
        email="charlie@example.com",
        display_name="Charlie",
    )
    db_session.add(charlie)
    await db_session.commit()
    await db_session.refresh(charlie)
    charlie_headers = make_session_headers(test_settings, charlie)

    # Alice enables auto_archive_enabled on the shared feed; Bob also subscribes
    feed_url = "https://archive.example.com/rss.xml"
    r1 = await client.post(
        "/api/v1/subscriptions",
        json={"url": feed_url, "auto_archive_enabled": True},
        headers=alice_headers,
    )
    assert r1.status_code == 201
    feed_id = UUID(r1.json()["feed_id"])

    r2 = await client.post(
        "/api/v1/subscriptions",
        json={"url": feed_url, "auto_archive_enabled": False},
        headers=bob_headers,
    )
    assert r2.status_code == 201

    # Poll feed -> auto-enqueues a single EntryArchive
    rss_xml = b"""<?xml version="1.0"?>
    <rss version="2.0"><channel><title>Archive Feed</title>
      <item>
        <guid>arch-1</guid>
        <title>Important Longform Report</title>
        <link>https://archive.example.com/report</link>
        <description><![CDATA[<p>Deep dive content.</p>]]></description>
      </item>
    </channel></rss>
    """

    async def public_resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    feed = await db_session.get(Feed, feed_id)
    assert feed is not None
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, content=rss_xml))
    ) as mock_http:
        poll_res = await poll_feed(
            db_session,
            feed,
            settings=test_settings,
            client=mock_http,
            resolver=public_resolver,
            now=datetime.now(UTC),
        )
    assert poll_res.new_entries == 1

    entry = (
        await db_session.execute(select(Entry).where(Entry.feed_id == feed_id))
    ).scalar_one()

    # Bob triggers archive on the same entry -> deduplicated (still 1 EntryArchive row)
    bob_trigger = await client.post(
        f"/api/v1/entries/{entry.id}/archive",
        headers=bob_headers,
    )
    assert bob_trigger.status_code == 202
    archive_count = (await db_session.execute(select(func.count(EntryArchive.id)))).scalar_one()
    assert archive_count == 1

    # Worker processes pending archive using FakePDFRenderer + FilesystemStorageBackend
    processed = await run_archive_cycle(
        db_manager,
        settings=test_settings,
        renderer=FakePDFRenderer(),
    )
    assert len(processed) == 1
    assert processed[0].status == "completed"
    assert processed[0].storage_key == f"{feed_id}/{entry.id}.pdf"
    assert (processed[0].file_size_bytes or 0) > 0

    # Both Alice and Bob can check status and download the deduplicated PDF
    for hdrs in (alice_headers, bob_headers):
        meta = await client.get(f"/api/v1/entries/{entry.id}/archive", headers=hdrs)
        assert meta.status_code == 200
        assert meta.json()["status"] == "completed"

        dl = await client.get(f"/api/v1/entries/{entry.id}/archive/download", headers=hdrs)
        assert dl.status_code == 200
        assert dl.headers["content-type"] == "application/pdf"
        assert dl.content.startswith(b"%PDF-1.4")

    # Charlie (unsubscribed) gets 404
    assert (
        await client.get(f"/api/v1/entries/{entry.id}/archive/download", headers=charlie_headers)
    ).status_code == 404

    # Silence unused import check for Subscription if needed
    assert Subscription.__tablename__ == "subscriptions"

"""Pluggable StorageBackend interface with filesystem and S3-compatible implementations."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any
from uuid import UUID

import boto3
from botocore.exceptions import ClientError

from ulakrss.config import Settings, get_settings


class StorageError(RuntimeError):
    """Raised when an archive storage operation fails."""


class StorageNotFoundError(FileNotFoundError):
    """Raised when an archived object does not exist in storage."""


def build_archive_storage_key(feed_id: UUID, entry_id: UUID, fmt: str = "pdf") -> str:
    """Return canonical deduplicated object key `{feed_id}/{entry_id}.{fmt}`."""
    return f"{feed_id}/{entry_id}.{fmt}"


class StorageBackend(ABC):
    """Abstract storage interface for archived article blobs."""

    backend_name: str

    @abstractmethod
    async def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/pdf",
    ) -> int:
        """Persist bytes at `key` and return the stored byte length."""

    @abstractmethod
    async def get_bytes(self, key: str) -> bytes:
        """Retrieve raw bytes from `key` or raise StorageNotFoundError."""

    @abstractmethod
    async def exists(self, key: str) -> bool:
        """Return True if an object exists at `key`."""

    @abstractmethod
    async def delete(self, key: str) -> None:
        """Delete the object at `key` if present."""


class FilesystemStorageBackend(StorageBackend):
    """Local/PVC filesystem archive backend with path-traversal protection."""

    backend_name = "filesystem"

    def __init__(self, base_path: str | Path) -> None:
        self._base_dir = Path(base_path).expanduser().resolve()

    def _resolve_key(self, key: str) -> Path:
        cleaned = key.lstrip("/")
        target = (self._base_dir / cleaned).resolve()
        try:
            target.relative_to(self._base_dir)
        except ValueError as exc:
            raise StorageError(f"Storage key escapes archive root: {key!r}") from exc
        return target

    async def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/pdf",
    ) -> int:
        target = self._resolve_key(key)

        def _write() -> int:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(target.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(target)
            return len(data)

        return await asyncio.to_thread(_write)

    async def get_bytes(self, key: str) -> bytes:
        target = self._resolve_key(key)

        def _read() -> bytes:
            if not target.is_file():
                raise StorageNotFoundError(f"Archive not found: {key}")
            return target.read_bytes()

        return await asyncio.to_thread(_read)

    async def exists(self, key: str) -> bool:
        target = self._resolve_key(key)
        return await asyncio.to_thread(target.is_file)

    async def delete(self, key: str) -> None:
        target = self._resolve_key(key)

        def _unlink() -> None:
            if target.exists():
                target.unlink()

        await asyncio.to_thread(_unlink)


class S3StorageBackend(StorageBackend):
    """S3-compatible object store backend (MinIO, SeaweedFS, AWS S3, Cloudflare R2)."""

    backend_name = "s3"

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str | None = None,
        region_name: str = "us-east-1",
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        s3_client: Any | None = None,
    ) -> None:
        if not bucket:
            raise StorageError("S3_BUCKET must be configured when archive_storage_backend='s3'.")
        self._bucket = bucket
        self._client = s3_client or boto3.client(
            "s3",
            endpoint_url=endpoint_url or None,
            region_name=region_name,
            aws_access_key_id=access_key_id or None,
            aws_secret_access_key=secret_access_key or None,
        )

    async def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/pdf",
    ) -> int:
        def _put() -> int:
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
            )
            return len(data)

        try:
            return await asyncio.to_thread(_put)
        except Exception as exc:
            raise StorageError(f"Failed to upload archive {key!r} to S3: {exc}") from exc

    async def get_bytes(self, key: str) -> bytes:
        def _get() -> bytes:
            try:
                response = self._client.get_object(Bucket=self._bucket, Key=key)
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", ""))
                if code in {"NoSuchKey", "404", "NotFound"}:
                    raise StorageNotFoundError(f"Archive not found in S3: {key}") from exc
                raise StorageError(f"Failed to fetch archive {key!r} from S3: {exc}") from exc
            body = response["Body"]
            return bytes(body.read())

        return await asyncio.to_thread(_get)

    async def exists(self, key: str) -> bool:
        def _head() -> bool:
            try:
                self._client.head_object(Bucket=self._bucket, Key=key)
                return True
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", ""))
                if code in {"404", "NoSuchKey", "NotFound"}:
                    return False
                raise StorageError(f"Failed to stat archive {key!r} in S3: {exc}") from exc

        return await asyncio.to_thread(_head)

    async def delete(self, key: str) -> None:
        def _delete() -> None:
            self._client.delete_object(Bucket=self._bucket, Key=key)

        try:
            await asyncio.to_thread(_delete)
        except Exception as exc:
            raise StorageError(f"Failed to delete archive {key!r} from S3: {exc}") from exc


def get_storage_backend(settings: Settings | None = None) -> StorageBackend:
    """Instantiate the configured StorageBackend (`filesystem` or `s3`)."""
    cfg = settings or get_settings()
    backend = cfg.archive_storage_backend.strip().lower()
    if backend == "filesystem":
        return FilesystemStorageBackend(cfg.archive_local_path)
    if backend == "s3":
        return S3StorageBackend(
            bucket=cfg.s3_bucket or "",
            endpoint_url=cfg.s3_endpoint_url,
            region_name=cfg.s3_region,
            access_key_id=(
                cfg.s3_access_key_id.get_secret_value() if cfg.s3_access_key_id else None
            ),
            secret_access_key=(
                cfg.s3_secret_access_key.get_secret_value() if cfg.s3_secret_access_key else None
            ),
        )
    raise StorageError(f"Unsupported archive storage backend: {backend!r}")

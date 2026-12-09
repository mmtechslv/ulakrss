"""Transport-boundary SSRF IP pinning, PDF fetcher, and LLM outbound policy tests."""

from __future__ import annotations

import ssl
from collections.abc import Callable
from typing import Any
from uuid import UUID

import httpcore
import httpx
import litellm
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import make_session_headers
from ulakrss.config import Settings
from ulakrss.core.security import SecretBox
from ulakrss.core.ssrf import (
    _ACTIVE_ALLOWED_ENDPOINTS_VAR,
    SSRFAsyncHTTPTransport,
    SSRFBlockedError,
    SSRFSyncHTTPTransport,
    safe_fetch,
)
from ulakrss.db.models import User, UserAIConfig
from ulakrss.services.ai.llm import LiteLLMClient, LLMServiceError, ResolvedLLMConfig
from ulakrss.services.archive.pdf import build_ssrf_safe_url_fetcher


class _FakeSSLObject:
    def selected_alpn_protocol(self) -> str | None:
        return None


class _FakeAsyncNetworkStream(httpcore.AsyncNetworkStream):
    def __init__(
        self,
        responder: Callable[[bytes], bytes],
        tls_calls: list[str | None],
    ) -> None:
        self._responder = responder
        self._tls_calls = tls_calls
        self._req_buf = bytearray()
        self._resp_buf: bytes | None = None
        self._offset = 0

    async def read(
        self, max_bytes: int, timeout: float | None = None  # noqa: ASYNC109
    ) -> bytes:
        del timeout
        if self._resp_buf is None:
            self._resp_buf = self._responder(bytes(self._req_buf))
        if self._offset >= len(self._resp_buf):
            return b""
        chunk = self._resp_buf[self._offset : self._offset + max_bytes]
        self._offset += len(chunk)
        return chunk

    async def write(
        self, buffer: bytes, timeout: float | None = None  # noqa: ASYNC109
    ) -> None:
        del timeout
        self._req_buf.extend(buffer)

    async def aclose(self) -> None:
        return None

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> httpcore.AsyncNetworkStream:
        del ssl_context, timeout
        self._tls_calls.append(server_hostname)
        return self

    def get_extra_info(self, info: str) -> Any:
        if info == "ssl_object":
            return _FakeSSLObject()
        return None


class _RecordingAsyncBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, responder: Callable[[bytes], bytes]) -> None:
        self._responder = responder
        self.tcp_calls: list[tuple[str, int]] = []
        self.tls_hostnames: list[str | None] = []
        self.raw_requests: list[bytes] = []

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        del timeout, local_address, socket_options
        self.tcp_calls.append((host, port))

        def _capture_and_reply(req_bytes: bytes) -> bytes:
            self.raw_requests.append(req_bytes)
            return self._responder(req_bytes)

        return _FakeAsyncNetworkStream(_capture_and_reply, self.tls_hostnames)

    async def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Any = None  # noqa: ASYNC109
    ) -> httpcore.AsyncNetworkStream:
        del path, timeout, socket_options
        raise AssertionError("Unix sockets must never be dialed.")

    async def sleep(self, seconds: float) -> None:
        del seconds


class _FakeSyncNetworkStream(httpcore.NetworkStream):
    def __init__(
        self,
        responder: Callable[[bytes], bytes],
        tls_calls: list[str | None],
    ) -> None:
        self._responder = responder
        self._tls_calls = tls_calls
        self._req_buf = bytearray()
        self._resp_buf: bytes | None = None
        self._offset = 0

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        del timeout
        if self._resp_buf is None:
            self._resp_buf = self._responder(bytes(self._req_buf))
        if self._offset >= len(self._resp_buf):
            return b""
        chunk = self._resp_buf[self._offset : self._offset + max_bytes]
        self._offset += len(chunk)
        return chunk

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        del timeout
        self._req_buf.extend(buffer)

    def close(self) -> None:
        return None

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        del ssl_context, timeout
        self._tls_calls.append(server_hostname)
        return self

    def get_extra_info(self, info: str) -> Any:
        if info == "ssl_object":
            return _FakeSSLObject()
        return None


class _RecordingSyncBackend(httpcore.NetworkBackend):
    def __init__(self, responder: Callable[[bytes], bytes]) -> None:
        self._responder = responder
        self.tcp_calls: list[tuple[str, int]] = []
        self.tls_hostnames: list[str | None] = []
        self.raw_requests: list[bytes] = []

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        del timeout, local_address, socket_options
        self.tcp_calls.append((host, port))

        def _capture_and_reply(req_bytes: bytes) -> bytes:
            self.raw_requests.append(req_bytes)
            return self._responder(req_bytes)

        return _FakeSyncNetworkStream(_capture_and_reply, self.tls_hostnames)

    def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Any = None
    ) -> httpcore.NetworkStream:
        del path, timeout, socket_options
        raise AssertionError("Unix sockets must never be dialed.")

    def sleep(self, seconds: float) -> None:
        del seconds


@pytest.mark.asyncio
async def test_async_transport_pins_validated_ip_preserves_sni_and_blocks_rebinding() -> None:
    dns_calls = 0

    async def rebinding_resolver(_host: str, _port: int) -> list[str]:
        nonlocal dns_calls
        dns_calls += 1
        # Only the first lookup happens before TCP connect; any second lookup would be internal.
        return ["93.184.216.34"] if dns_calls == 1 else ["127.0.0.1"]

    backend = _RecordingAsyncBackend(
        lambda _req: (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n\r\nOK"
        )
    )
    transport = SSRFAsyncHTTPTransport(resolver=rebinding_resolver, network_backend=backend)
    async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
        resp = await safe_fetch(
            "https://public.example.com/feed.xml",
            client=client,
            resolver=rebinding_resolver,
        )

    assert resp.status_code == 200
    assert resp.content == b"OK"
    assert dns_calls == 1
    assert backend.tcp_calls == [("93.184.216.34", 443)]
    assert backend.tls_hostnames == ["public.example.com"]
    assert b"Host: public.example.com\r\n" in backend.raw_requests[0]


@pytest.mark.asyncio
async def test_async_transport_refuses_redirect_to_metadata_before_connecting() -> None:
    async def resolver(host: str, _port: int) -> list[str]:
        if host == "public.example.com":
            return ["93.184.216.34"]
        return ["169.254.169.254"]

    backend = _RecordingAsyncBackend(
        lambda _req: (
            b"HTTP/1.1 302 Found\r\n"
            b"Location: http://169.254.169.254/latest/meta-data/\r\n"
            b"Content-Length: 0\r\n\r\n"
        )
    )
    transport = SSRFAsyncHTTPTransport(resolver=resolver, network_backend=backend)
    async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
        with pytest.raises(SSRFBlockedError):
            await safe_fetch("https://public.example.com/start", client=client, resolver=resolver)

    # Only the validated initial hop opened TCP; metadata IP was never dialed.
    assert backend.tcp_calls == [("93.184.216.34", 443)]


def test_sync_pdf_fetcher_pins_ip_preserves_tls_and_blocks_unsafe_redirect() -> None:
    def sync_resolver(host: str, _port: int) -> list[str]:
        if host == "news.example.com":
            return ["93.184.216.34"]
        return ["127.0.0.1"]

    backend = _RecordingSyncBackend(
        lambda _req: (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/html; charset=utf-8\r\n"
            b"Content-Length: 9\r\n\r\n"
            b"<p>Hi</p>"
        )
    )
    transport = SSRFSyncHTTPTransport(resolver=sync_resolver, network_backend=backend)
    with httpx.Client(transport=transport, follow_redirects=False) as sync_client:
        fetcher = build_ssrf_safe_url_fetcher(client=sync_client, resolver=sync_resolver)
        res = fetcher("https://news.example.com/article.html")
        assert res["string"] == b"<p>Hi</p>"
        assert backend.tcp_calls == [("93.184.216.34", 443)]
        assert backend.tls_hostnames == ["news.example.com"]
        assert b"Host: news.example.com\r\n" in backend.raw_requests[0]

    # Redirect hop to loopback is blocked prior to TCP connection
    redir_backend = _RecordingSyncBackend(
        lambda _req: (
            b"HTTP/1.1 302 Found\r\n"
            b"Location: http://internal.local/secret\r\n"
            b"Content-Length: 0\r\n\r\n"
        )
    )
    redir_transport = SSRFSyncHTTPTransport(resolver=sync_resolver, network_backend=redir_backend)
    with httpx.Client(transport=redir_transport, follow_redirects=False) as redir_client:
        fetcher = build_ssrf_safe_url_fetcher(client=redir_client, resolver=sync_resolver)
        with pytest.raises(SSRFBlockedError):
            fetcher("https://news.example.com/redirect")
        assert redir_backend.tcp_calls == [("93.184.216.34", 443)]


@pytest.mark.asyncio
async def test_ai_config_and_litellm_enforce_outbound_policy_and_allowlist(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    alice: User,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = make_session_headers(test_settings, alice)

    # 1. Disallowed private/metadata/loopback base_url rejected at save time (POST & PATCH)
    for bad_url in (
        "http://127.0.0.1:8080/v1",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.15:11434",
        "http://localhost:11434",
    ):
        resp = await client.post(
            "/api/v1/ai-configs",
            json={
                "provider": "openai_compatible",
                "model_name": "qwen2.5",
                "base_url": bad_url,
                "api_key": "sk-secret-do-not-leak",
            },
            headers=headers,
        )
        assert resp.status_code == 400
        assert "sk-secret-do-not-leak" not in resp.text

    valid_resp = await client.post(
        "/api/v1/ai-configs",
        json={
            "provider": "openai",
            "model_name": "gpt-4o-mini",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-valid-secret-key",
        },
        headers=headers,
    )
    assert valid_resp.status_code == 201
    cfg_id = UUID(valid_resp.json()["id"])

    patch_bad = await client.patch(
        f"/api/v1/ai-configs/{cfg_id}",
        json={"base_url": "http://192.168.1.20:11434"},
        headers=headers,
    )
    assert patch_bad.status_code == 400

    # 2. Simulate a saved disallowed endpoint already in DB -> verify all 3 LiteLLM paths refuse
    # BEFORE calling litellm.acompletion, and never leak the API key.
    stored = await db_session.get(UserAIConfig, cfg_id)
    assert stored is not None
    stored.base_url = "http://10.0.0.8:11434/v1"
    await db_session.commit()

    calls: list[dict[str, Any]] = []

    async def spy_acompletion(**kwargs: Any) -> Any:
        calls.append(kwargs)
        raise AssertionError("litellm.acompletion must not be invoked for disallowed base_url!")

    monkeypatch.setattr(litellm, "acompletion", spy_acompletion)

    cfg_no_allowlist = Settings(
        encryption_key=SecretStr(Fernet.generate_key().decode()),
        llm_allowed_private_endpoints="",
    )
    llm_client = LiteLLMClient(settings=cfg_no_allowlist)
    bad_resolved = ResolvedLLMConfig(
        provider="openai_compatible",
        model_name="qwen2.5",
        litellm_model="openai/qwen2.5",
        base_url="http://10.0.0.8:11434/v1",
        api_key="sk-secret-must-never-appear",
    )

    ok, _ms, err = await llm_client.test_connection(bad_resolved)
    assert ok is False
    assert err is not None and "blocked" in err.lower()
    assert "sk-secret-must-never-appear" not in err

    with pytest.raises(LLMServiceError, match="blocked"):
        await llm_client.generate_digest(bad_resolved, system_prompt="sys", user_prompt="usr")

    with pytest.raises(LLMServiceError, match="blocked"):
        async for _chunk in llm_client.stream_chat(
            bad_resolved,
            messages=[{"role": "user", "content": "hi"}],
        ):
            pass

    assert len(calls) == 0

    # 3. Also test via /api/v1/ai-configs/{id}/test HTTP route using real LiteLLMClient
    test_route = await client.post(f"/api/v1/ai-configs/{cfg_id}/test", headers=headers)
    assert test_route.status_code == 200
    assert test_route.json()["ok"] is False
    assert "blocked" in (test_route.json()["error"] or "").lower()
    raw_secret = SecretBox.from_settings(test_settings).decrypt_secret(
        stored.encrypted_api_key or ""
    )
    assert raw_secret not in test_route.text
    assert len(calls) == 0

    # 4. Operator allowlist permits explicit private LLM endpoints & standard cloud provider
    cfg_allowlist = Settings(
        encryption_key=SecretStr(Fernet.generate_key().decode()),
        llm_allowed_private_endpoints="http://ollama.internal:11434, 10.20.0.0/16",
    )

    async def allow_dns(host: str, _port: int) -> list[str]:
        if host == "ollama.internal":
            return ["10.20.0.5"]
        return ["169.254.169.254"]

    llm_allowed = LiteLLMClient(settings=cfg_allowlist, resolver=allow_dns)

    class _FakeResp:
        class _Choice:
            class _Msg:
                content = '{"headline":"OK","sections":[],"key_takeaways":[],"citations":[]}'

            message = _Msg()

        choices = [_Choice()]
        usage = None

    async def ok_acompletion(**kwargs: Any) -> Any:
        calls.append(kwargs)
        assert _ACTIVE_ALLOWED_ENDPOINTS_VAR.get() == (
            "http://ollama.internal:11434",
            "10.20.0.0/16",
        )
        return _FakeResp()

    monkeypatch.setattr(litellm, "acompletion", ok_acompletion)
    approved_cfg = ResolvedLLMConfig(
        provider="ollama",
        model_name="llama3.2",
        litellm_model="ollama/llama3.2",
        base_url="http://ollama.internal:11434",
    )
    ok_res, _, ok_err = await llm_allowed.test_connection(approved_cfg)
    assert ok_res is True
    assert ok_err is None
    digest, _ = await llm_allowed.generate_digest(approved_cfg, system_prompt="s", user_prompt="u")
    assert digest.headline == "OK"

    # Standard cloud endpoint without custom base_url also passes cleanly
    cloud_cfg = ResolvedLLMConfig(
        provider="openai",
        model_name="gpt-4o-mini",
        litellm_model="openai/gpt-4o-mini",
    )
    cloud_ok, _, _ = await llm_allowed.test_connection(cloud_cfg)
    assert cloud_ok is True

    # Metadata endpoint remains strictly blocked even when other private endpoints are approved
    metadata_cfg = ResolvedLLMConfig(
        provider="openai_compatible",
        model_name="x",
        litellm_model="openai/x",
        base_url="http://169.254.169.254/latest",
    )
    meta_ok, _, meta_err = await llm_allowed.test_connection(metadata_cfg)
    assert meta_ok is False
    assert meta_err and "blocked" in meta_err.lower()


@pytest.mark.asyncio
async def test_litellm_guarded_httpx_transport_blocks_redirect_to_metadata() -> None:
    from litellm.llms.custom_httpx import http_handler

    # Calling LiteLLMClient.__init__ installs the SSRF transport guard on AsyncHTTPHandler.
    LiteLLMClient(settings=Settings(llm_allowed_private_endpoints="http://ollama.internal:11434"))
    assert litellm.disable_aiohttp_transport is True

    async def resolver(host: str, _port: int) -> list[str]:
        if host == "ollama.internal":
            return ["10.20.0.5"]
        return ["169.254.169.254"]

    backend = _RecordingAsyncBackend(
        lambda _req: (
            b"HTTP/1.1 302 Found\r\n"
            b"Location: http://169.254.169.254/latest/meta-data/\r\n"
            b"Content-Length: 0\r\n\r\n"
        )
    )
    guarded = http_handler.AsyncHTTPHandler._create_httpx_transport()
    assert isinstance(guarded, SSRFAsyncHTTPTransport)

    transport = SSRFAsyncHTTPTransport(
        resolver=resolver,
        allowed_private_endpoints=("http://ollama.internal:11434",),
        network_backend=backend,
    )
    async with httpx.AsyncClient(transport=transport, follow_redirects=True) as client:
        with pytest.raises(SSRFBlockedError):
            await client.post("http://ollama.internal:11434/v1/chat/completions", json={})

    assert backend.tcp_calls == [("10.20.0.5", 11434)]

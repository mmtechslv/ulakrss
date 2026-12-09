"""Provider-agnostic async LLM client backed by LiteLLM with outbound SSRF policy."""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
import litellm

from ulakrss.config import Settings, get_settings
from ulakrss.core.ssrf import (
    _ACTIVE_ALLOWED_ENDPOINTS_VAR,
    _ACTIVE_RESOLVER_VAR,
    ResolverFn,
    SSRFAsyncHTTPTransport,
    SSRFBlockedError,
    validate_llm_base_url,
)
from ulakrss.schemas.ai import DashboardDigest

_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)
_LITELLM_SSRF_GUARD_INSTALLED = False


def install_litellm_ssrf_transport_guard() -> None:
    """Install an IP-pinned SSRF HTTPX transport guard into LiteLLM (idempotent)."""
    global _LITELLM_SSRF_GUARD_INSTALLED
    if _LITELLM_SSRF_GUARD_INSTALLED:
        return

    litellm.disable_aiohttp_transport = True

    from litellm.llms.custom_httpx import http_handler

    def _guarded_create_httpx_transport(
        http2: bool = False,
        verify: Any = True,
        cert: Any = None,
        limits: httpx.Limits = http_handler.DEFAULT_LIMITS,
    ) -> SSRFAsyncHTTPTransport:
        # Use IP-pinned SSRF transport so every provider request & redirect hop
        # validates against active outbound policy and dials validated IPs only.
        return SSRFAsyncHTTPTransport(
            verify=verify,
            cert=cert,
            http2=http2,
            limits=limits,
        )

    http_handler.AsyncHTTPHandler._create_httpx_transport = staticmethod(
        _guarded_create_httpx_transport
    )
    cache = getattr(litellm, "in_memory_llm_clients_cache", None)
    if cache is not None and hasattr(cache, "flush_cache"):
        cache.flush_cache()
    _LITELLM_SSRF_GUARD_INSTALLED = True


class LLMServiceError(RuntimeError):
    """Raised when an upstream LLM call fails or returns invalid structured output."""


@dataclass(frozen=True, slots=True)
class ResolvedLLMConfig:
    provider: str
    model_name: str
    litellm_model: str
    base_url: str | None = None
    api_key: str | None = field(default=None, repr=False)


def build_litellm_model(provider: str, model_name: str) -> str:
    """Normalize provider + model_name into LiteLLM's expected `provider/model` string."""
    cleaned_model = model_name.strip()
    cleaned_provider = provider.strip().lower()
    if "/" in cleaned_model:
        return cleaned_model
    if cleaned_provider in {"openai_compatible", "vllm"}:
        return f"openai/{cleaned_model}"
    if cleaned_provider:
        return f"{cleaned_provider}/{cleaned_model}"
    return cleaned_model


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    fence_match = _CODE_FENCE_RE.match(text)
    if fence_match:
        text = fence_match.group(1).strip()
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise LLMServiceError(f"LLM returned non-JSON digest output: {exc}") from exc
    if not isinstance(parsed, dict):
        raise LLMServiceError("LLM digest output must be a JSON object.")
    return parsed


class LLMClient(Protocol):
    """Protocol for structured digest generation and streaming chat."""

    async def generate_digest(
        self,
        config: ResolvedLLMConfig,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[DashboardDigest, dict[str, int]]: ...

    def stream_chat(
        self,
        config: ResolvedLLMConfig,
        *,
        messages: list[dict[str, str]],
    ) -> AsyncIterator[str]: ...

    async def test_connection(
        self,
        config: ResolvedLLMConfig,
    ) -> tuple[bool, int, str | None]: ...


class LiteLLMClient:
    """Production LLM client using LiteLLM across OpenAI, Anthropic, Gemini, Ollama, vLLM."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        resolver: ResolverFn | None = None,
    ) -> None:
        self._settings = settings
        self._resolver = resolver
        install_litellm_ssrf_transport_guard()

    async def _validate_outbound_config(self, config: ResolvedLLMConfig) -> tuple[str, ...]:
        cfg = self._settings or get_settings()
        allowed = cfg.allowed_llm_private_endpoints
        if config.base_url:
            try:
                await validate_llm_base_url(
                    config.base_url,
                    allowed_private_endpoints=allowed,
                    resolver=self._resolver,
                )
            except SSRFBlockedError as exc:
                raise LLMServiceError(f"LLM endpoint blocked by outbound policy: {exc}") from exc
        return allowed

    async def generate_digest(
        self,
        config: ResolvedLLMConfig,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[DashboardDigest, dict[str, int]]:
        allowed = await self._validate_outbound_config(config)
        kwargs: dict[str, Any] = {
            "model": config.litellm_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
        }
        if config.api_key:
            kwargs["api_key"] = config.api_key
        if config.base_url:
            kwargs["api_base"] = config.base_url

        allowed_token = _ACTIVE_ALLOWED_ENDPOINTS_VAR.set(allowed)
        resolver_token = _ACTIVE_RESOLVER_VAR.set(self._resolver)
        try:
            response = await litellm.acompletion(**kwargs)
        except SSRFBlockedError as exc:
            raise LLMServiceError(f"LLM endpoint blocked by outbound policy: {exc}") from exc
        except Exception as exc:
            if isinstance(exc.__cause__, SSRFBlockedError) or isinstance(
                exc.__context__, SSRFBlockedError
            ):
                raise LLMServiceError("LLM endpoint blocked by outbound policy.") from exc
            raise LLMServiceError(
                f"LLM request failed ({config.litellm_model}): {type(exc).__name__}"
            ) from exc
        finally:
            _ACTIVE_RESOLVER_VAR.reset(resolver_token)
            _ACTIVE_ALLOWED_ENDPOINTS_VAR.reset(allowed_token)

        choices = getattr(response, "choices", None) or []
        if not choices:
            raise LLMServiceError("LLM response did not contain any choices.")

        content = getattr(choices[0].message, "content", None)
        if not content or not isinstance(content, str):
            raise LLMServiceError("LLM response contained empty content.")

        data = _extract_json_object(content)
        try:
            digest = DashboardDigest.model_validate(data)
        except Exception as exc:
            raise LLMServiceError(f"LLM digest failed schema validation: {exc}") from exc

        usage_obj = getattr(response, "usage", None)
        token_usage: dict[str, int] = {}
        if usage_obj is not None:
            for field_name in ("prompt_tokens", "completion_tokens", "total_tokens"):
                val = getattr(usage_obj, field_name, None)
                if isinstance(val, int):
                    token_usage[field_name] = val

        return digest, token_usage

    async def stream_chat(
        self,
        config: ResolvedLLMConfig,
        *,
        messages: list[dict[str, str]],
    ) -> AsyncIterator[str]:
        allowed = await self._validate_outbound_config(config)
        kwargs: dict[str, Any] = {
            "model": config.litellm_model,
            "messages": messages,
            "stream": True,
            "temperature": 0.3,
        }
        if config.api_key:
            kwargs["api_key"] = config.api_key
        if config.base_url:
            kwargs["api_base"] = config.base_url

        allowed_token = _ACTIVE_ALLOWED_ENDPOINTS_VAR.set(allowed)
        resolver_token = _ACTIVE_RESOLVER_VAR.set(self._resolver)
        try:
            try:
                stream = await litellm.acompletion(**kwargs)
            except SSRFBlockedError as exc:
                raise LLMServiceError(f"LLM endpoint blocked by outbound policy: {exc}") from exc
            except Exception as exc:
                if isinstance(exc.__cause__, SSRFBlockedError) or isinstance(
                    exc.__context__, SSRFBlockedError
                ):
                    raise LLMServiceError("LLM endpoint blocked by outbound policy.") from exc
                raise LLMServiceError(
                    f"LLM streaming failed ({config.litellm_model}): {type(exc).__name__}"
                ) from exc

            async for chunk in stream:
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                content = getattr(delta, "content", None) if delta is not None else None
                if content:
                    yield str(content)
        finally:
            _ACTIVE_RESOLVER_VAR.reset(resolver_token)
            _ACTIVE_ALLOWED_ENDPOINTS_VAR.reset(allowed_token)

    async def test_connection(
        self,
        config: ResolvedLLMConfig,
    ) -> tuple[bool, int, str | None]:
        """Run a minimal completion to verify provider credentials and reachability."""
        start = time.perf_counter()
        try:
            allowed = await self._validate_outbound_config(config)
        except LLMServiceError as exc:
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            return False, elapsed_ms, str(exc)

        kwargs: dict[str, Any] = {
            "model": config.litellm_model,
            "messages": [{"role": "user", "content": "Reply with OK."}],
            "max_tokens": 8,
            "temperature": 0.0,
        }
        if config.api_key:
            kwargs["api_key"] = config.api_key
        if config.base_url:
            kwargs["api_base"] = config.base_url

        allowed_token = _ACTIVE_ALLOWED_ENDPOINTS_VAR.set(allowed)
        resolver_token = _ACTIVE_RESOLVER_VAR.set(self._resolver)
        start = time.perf_counter()
        try:
            await litellm.acompletion(**kwargs)
        except SSRFBlockedError as exc:
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            return False, elapsed_ms, f"LLM endpoint blocked by outbound policy: {exc}"
        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            if isinstance(exc.__cause__, SSRFBlockedError) or isinstance(
                exc.__context__, SSRFBlockedError
            ):
                return False, elapsed_ms, "LLM endpoint blocked by outbound policy."
            return False, elapsed_ms, f"{type(exc).__name__}"
        finally:
            _ACTIVE_RESOLVER_VAR.reset(resolver_token)
            _ACTIVE_ALLOWED_ENDPOINTS_VAR.reset(allowed_token)
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        return True, elapsed_ms, None

    async def generate_tags(
        self,
        config: ResolvedLLMConfig,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> list[str]:
        """Generate short topic tags using a small/mini LLM with outbound policy checks."""
        allowed = await self._validate_outbound_config(config)
        kwargs: dict[str, Any] = {
            "model": config.litellm_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": 160,
            "temperature": 0.1,
        }
        if config.api_key:
            kwargs["api_key"] = config.api_key
        if config.base_url:
            kwargs["api_base"] = config.base_url

        allowed_token = _ACTIVE_ALLOWED_ENDPOINTS_VAR.set(allowed)
        resolver_token = _ACTIVE_RESOLVER_VAR.set(self._resolver)
        try:
            response = await litellm.acompletion(**kwargs)
        except SSRFBlockedError as exc:
            raise LLMServiceError(f"LLM endpoint blocked by outbound policy: {exc}") from exc
        except Exception as exc:
            if isinstance(exc.__cause__, SSRFBlockedError) or isinstance(
                exc.__context__, SSRFBlockedError
            ):
                raise LLMServiceError("LLM endpoint blocked by outbound policy.") from exc
            raise LLMServiceError(
                f"LLM tagging failed ({config.litellm_model}): {type(exc).__name__}"
            ) from exc
        finally:
            _ACTIVE_RESOLVER_VAR.reset(resolver_token)
            _ACTIVE_ALLOWED_ENDPOINTS_VAR.reset(allowed_token)

        choices = getattr(response, "choices", None) or []
        if not choices:
            return []
        content = getattr(choices[0].message, "content", None)
        if not content or not isinstance(content, str):
            return []

        data = _extract_json_object(content)
        raw_tags = data.get("tags")
        if not isinstance(raw_tags, list):
            return []
        return [str(item) for item in raw_tags if isinstance(item, str)]

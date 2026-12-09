"""Provider-agnostic async LLM client backed by LiteLLM."""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

import litellm

from ulakrss.schemas.ai import DashboardDigest

_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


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

    async def generate_digest(
        self,
        config: ResolvedLLMConfig,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[DashboardDigest, dict[str, int]]:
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

        try:
            response = await litellm.acompletion(**kwargs)
        except Exception as exc:
            raise LLMServiceError(
                f"LLM request failed ({config.litellm_model}): {type(exc).__name__}"
            ) from exc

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

        try:
            stream = await litellm.acompletion(**kwargs)
        except Exception as exc:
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

    async def test_connection(
        self,
        config: ResolvedLLMConfig,
    ) -> tuple[bool, int, str | None]:
        """Run a minimal completion to verify provider credentials and reachability."""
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

        start = time.perf_counter()
        try:
            await litellm.acompletion(**kwargs)
        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            return False, elapsed_ms, f"{type(exc).__name__}"
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        return True, elapsed_ms, None

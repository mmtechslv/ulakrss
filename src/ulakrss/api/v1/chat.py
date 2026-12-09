"""Interactive Agent Chat SSE streaming endpoint grounded in subscribed RSS entries."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.auth.dependencies import AuthContext, require_scope
from ulakrss.config import Settings, get_settings
from ulakrss.db.session import get_db_session
from ulakrss.schemas.ai import ChatStreamRequest
from ulakrss.services.ai.chat import build_chat_messages, retrieve_chat_context_entries
from ulakrss.services.ai.dashboards import AIConfigMissingError, resolve_user_ai_config
from ulakrss.services.ai.llm import LiteLLMClient, LLMClient, LLMServiceError

router = APIRouter(prefix="/chat", tags=["chat"])

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def get_llm_client(settings: Settings = Depends(get_settings)) -> LLMClient:
    """FastAPI dependency returning the LLMClient (overrideable in tests)."""
    return LiteLLMClient(settings=settings)


def _format_sse(event: str, data: object) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@router.post("/stream")
async def stream_chat(
    body: ChatStreamRequest,
    auth: AuthContext = Depends(require_scope("ai:write")),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    llm_client: LLMClient = Depends(get_llm_client),
) -> StreamingResponse:
    """Retrieve relevant subscribed RSS entries via FTS + recency and stream a cited answer."""
    try:
        resolved_ai = await resolve_user_ai_config(
            session,
            user_id=auth.user.id,
            settings=settings,
            ai_config_id=body.ai_config_id,
        )
    except AIConfigMissingError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    context_entries = await retrieve_chat_context_entries(
        session,
        user_id=auth.user.id,
        query=body.message,
        feed_ids=body.feed_ids,
        timeframe_days=body.timeframe_days,
    )
    messages = build_chat_messages(
        user_message=body.message,
        history=body.history,
        context_entries=context_entries,
    )
    sources_payload = [
        {
            "entry_id": str(entry.id),
            "feed_id": str(entry.feed_id),
            "title": entry.title,
            "url": entry.url,
            "published_at": entry.published_at.isoformat(),
        }
        for entry in context_entries
    ]

    async def _event_generator() -> AsyncIterator[str]:
        yield _format_sse("sources", {"sources": sources_payload})
        try:
            async for delta in llm_client.stream_chat(resolved_ai, messages=messages):
                yield _format_sse("delta", {"content": delta})
            yield _format_sse("done", {"model_used": resolved_ai.litellm_model})
        except LLMServiceError as exc:
            yield _format_sse("error", {"detail": str(exc)})

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )

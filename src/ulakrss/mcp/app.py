"""Standalone zero-secret MCP server entrypoint (`uvicorn ulakrss.mcp.app:app`).

Holds zero database credentials, zero encryption keys, and zero OIDC/admin secrets.
Communicates exclusively with the internal UlakRSS API (`ULAKRSS_API_URL`) using
each caller's forwarded Bearer Personal Access Token.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from ulakrss import __version__
from ulakrss.core.middleware import SecurityHeadersMiddleware
from ulakrss.mcp.server import build_mcp_server


def create_mcp_app(
    *,
    api_base_url: str | None = None,
    timeout_seconds: float | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    enable_hsts: bool = False,
) -> FastAPI:
    """Create the standalone zero-secret MCP FastAPI application."""
    resolved_url = (
        api_base_url
        if api_base_url is not None
        else os.getenv("ULAKRSS_API_URL", "http://127.0.0.1:8000")
    ).strip().rstrip("/")
    resolved_timeout = (
        timeout_seconds
        if timeout_seconds is not None
        else float(os.getenv("MCP_UPSTREAM_TIMEOUT_SECONDS", "60"))
    )

    mcp_server, mcp_asgi_app = build_mcp_server(
        api_base_url=resolved_url,
        timeout_seconds=resolved_timeout,
        transport=transport,
    )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        async with mcp_server.session_manager.run():
            yield

    application = FastAPI(
        title="UlakRSS MCP Server",
        version=__version__,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        lifespan=_lifespan,
    )
    application.add_middleware(SecurityHeadersMiddleware, enable_hsts=enable_hsts)

    @application.get("/health")
    async def health() -> JSONResponse:
        return JSONResponse({"status": "ok", "service": "ulakrss-mcp", "version": __version__})

    application.mount("/mcp", mcp_asgi_app)
    application.state.mcp_server = mcp_server
    return application


app = create_mcp_app()

"""FastAPI application entrypoint (`uvicorn ulakrss.main:app`)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ulakrss import __version__
from ulakrss.api.router import api_v1_router
from ulakrss.config import Settings, get_settings
from ulakrss.core.middleware import SecurityHeadersMiddleware
from ulakrss.core.ratelimit import SlidingWindowRateLimiter
from ulakrss.db.session import get_db_manager
from ulakrss.mcp.server import build_mcp_server
from ulakrss.services.ai.llm import LLMClient


def create_app(
    settings: Settings | None = None,
    *,
    session_factory_getter: Callable[[], async_sessionmaker[AsyncSession]] | None = None,
    llm_client_getter: Callable[[], LLMClient] | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance with /api/v1 and /mcp."""
    cfg = settings or get_settings()
    mcp_server, mcp_asgi_app = build_mcp_server(
        settings_getter=lambda: cfg,
        session_factory_getter=session_factory_getter,
        llm_client_getter=llm_client_getter,
    )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        async with mcp_server.session_manager.run():
            yield
        if session_factory_getter is None:
            await get_db_manager().dispose()

    application = FastAPI(
        title=cfg.app_name,
        version=__version__,
        description=(
            "Self-hostable, multi-user RSS reader and AI-powered news intelligence hub."
        ),
        openapi_url="/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=_lifespan,
    )
    # Starlette executes middleware in LIFO order: add SecurityHeadersMiddleware last
    # so it wraps all responses (including CORS preflights and error responses).
    if cfg.allowed_cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.allowed_cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    application.add_middleware(
        SecurityHeadersMiddleware,
        enable_hsts=cfg.session_cookie_secure,
    )

    application.include_router(api_v1_router)
    application.mount("/mcp", mcp_asgi_app)
    application.state.mcp_server = mcp_server
    application.state.auth_rate_limiter = SlidingWindowRateLimiter()

    # Serve pre-built Web UI (web/dist) statically when present (e.g. Docker image / local build).
    for candidate in (
        Path.cwd() / "web" / "dist",
        Path(__file__).resolve().parents[2] / "web" / "dist",
    ):
        index_html = candidate / "index.html"
        if index_html.is_file():
            @application.get("/admin/login", include_in_schema=False)
            async def _admin_login_spa(_index: Path = index_html) -> FileResponse:
                return FileResponse(_index)

            application.mount("/", StaticFiles(directory=str(candidate), html=True), name="web")
            break

    return application


app = create_app()

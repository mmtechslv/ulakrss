"""FastAPI application entrypoint (`uvicorn ulakrss.main:app`)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ulakrss import __version__
from ulakrss.api.router import api_v1_router
from ulakrss.config import Settings, get_settings
from ulakrss.core.middleware import SecurityHeadersMiddleware
from ulakrss.core.ratelimit import SlidingWindowRateLimiter
from ulakrss.db.session import get_db_manager


def _find_web_dist() -> Path | None:
    for candidate in (
        Path.cwd() / "web" / "dist",
        Path(__file__).resolve().parents[2] / "web" / "dist",
    ):
        if (candidate / "index.html").is_file():
            return candidate
    return None


def _render_runtime_config_js(api_base_url: str) -> str:
    payload = {"apiBaseUrl": api_base_url.rstrip("/")}
    return f"window.__ULAKRSS_CONFIG__ = {json.dumps(payload)};\n"


def create_app(
    settings: Settings | None = None,
    *,
    session_factory_getter: Callable[[], async_sessionmaker[AsyncSession]] | None = None,
) -> FastAPI:
    """Create and configure the UlakRSS API FastAPI application (no mounted /mcp)."""
    cfg = settings or get_settings()

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        if session_factory_getter is None:
            await get_db_manager().dispose()

    application = FastAPI(
        title=cfg.app_name,
        version=__version__,
        description=(
            "Self-hostable, multi-user RSS reader and AI-powered news intelligence hub."
        ),
        openapi_url="/openapi.json" if cfg.enable_api_docs else None,
        docs_url="/docs" if cfg.enable_api_docs else None,
        redoc_url="/redoc" if cfg.enable_api_docs else None,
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
    application.state.auth_rate_limiter = SlidingWindowRateLimiter()

    # Serve pre-built Web UI (web/dist) statically when SERVE_WEB_UI=true (Docker Compose / dev).
    # In split Kubernetes deployments, SERVE_WEB_UI=false and `ulakrss.web_app:app` serves web/dist.
    if cfg.serve_web_ui:
        web_dist = _find_web_dist()
        if web_dist is not None:
            index_html = web_dist / "index.html"
            config_js = _render_runtime_config_js(cfg.api_public_url)

            @application.get("/config.js", include_in_schema=False)
            async def _runtime_config_js() -> Response:
                return Response(
                    content=config_js,
                    media_type="application/javascript",
                    headers={"Cache-Control": "no-store"},
                )

            @application.get("/admin/login", include_in_schema=False)
            async def _admin_login_spa(_index: Path = index_html) -> FileResponse:
                return FileResponse(_index)

            application.mount("/", StaticFiles(directory=str(web_dist), html=True), name="web")

    return application


app = create_app()

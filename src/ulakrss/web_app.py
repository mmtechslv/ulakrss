"""Dedicated zero-secret Web UI static server (`uvicorn ulakrss.web_app:app`).

Serves ONLY the built React SPA (`web/dist`), `/config.js`, and `/healthz`.
Holds zero database credentials, zero encryption keys, and exposes zero `/api/*` or `/mcp/*` routes.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from ulakrss import __version__
from ulakrss.core.middleware import SecurityHeadersMiddleware


def _find_web_dist(explicit_dir: Path | None = None) -> Path | None:
    candidates: list[Path] = []
    if explicit_dir is not None:
        candidates.append(explicit_dir)
    candidates.extend(
        [
            Path.cwd() / "web" / "dist",
            Path(__file__).resolve().parents[2] / "web" / "dist",
        ]
    )
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return None


def create_web_app(
    *,
    api_public_url: str | None = None,
    enable_hsts: bool | None = None,
    web_dist_dir: Path | None = None,
) -> FastAPI:
    """Create the standalone zero-secret Web UI ASGI app."""
    resolved_api_url = (
        api_public_url if api_public_url is not None else os.getenv("API_PUBLIC_URL", "")
    ).strip().rstrip("/")
    resolved_hsts = (
        enable_hsts
        if enable_hsts is not None
        else os.getenv("SESSION_COOKIE_SECURE", "true").lower() in {"1", "true", "yes"}
    )
    config_js = (
        f"window.__ULAKRSS_CONFIG__ = {json.dumps({'apiBaseUrl': resolved_api_url})};\n"
    )

    application = FastAPI(
        title="UlakRSS Web UI",
        version=__version__,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )
    application.add_middleware(SecurityHeadersMiddleware, enable_hsts=resolved_hsts)

    @application.get("/healthz")
    async def healthz() -> JSONResponse:
        return JSONResponse({"status": "ok", "service": "ulakrss-web", "version": __version__})

    @application.get("/config.js")
    async def runtime_config_js() -> Response:
        return Response(
            content=config_js,
            media_type="application/javascript",
            headers={"Cache-Control": "no-store"},
        )

    web_dist = _find_web_dist(web_dist_dir)
    if web_dist is not None:
        index_html = web_dist / "index.html"

        @application.get("/admin/login")
        async def admin_login_spa(_index: Path = index_html) -> FileResponse:
            return FileResponse(_index)

        application.mount("/", StaticFiles(directory=str(web_dist), html=True), name="web")

    return application


app = create_web_app()

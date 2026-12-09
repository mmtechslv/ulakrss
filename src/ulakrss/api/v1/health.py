"""Health check endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss import __version__
from ulakrss.db.session import get_db_session
from ulakrss.schemas.common import HealthResponse, LivenessResponse

router = APIRouter(tags=["health"])


@router.get("/health/live", response_model=LivenessResponse)
async def liveness_check() -> LivenessResponse:
    """Lightweight liveness probe without database dependency."""
    return LivenessResponse(status="ok", version=__version__)


@router.get("/health", response_model=HealthResponse)
async def health_check(session: AsyncSession = Depends(get_db_session)) -> HealthResponse:
    """Readiness probe verifying API and database connectivity."""
    await session.execute(text("SELECT 1"))
    dialect = session.get_bind().dialect.name
    return HealthResponse(status="ok", version=__version__, database_dialect=dialect)

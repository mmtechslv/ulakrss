"""Root API router mounting versioned /api/v1 endpoints."""

from fastapi import APIRouter

from ulakrss.api.v1 import (
    admin,
    ai_configs,
    archives,
    auth,
    chat,
    dashboards,
    entries,
    health,
    queue,
    subscriptions,
)

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(health.router)
api_v1_router.include_router(auth.router)
api_v1_router.include_router(admin.router)
api_v1_router.include_router(subscriptions.router)
api_v1_router.include_router(entries.router)
api_v1_router.include_router(archives.router)
api_v1_router.include_router(ai_configs.router)
api_v1_router.include_router(dashboards.router)
api_v1_router.include_router(chat.router)
api_v1_router.include_router(queue.router)

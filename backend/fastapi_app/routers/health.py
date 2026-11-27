"""
fastapi_app/routers/health.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Thin health & integration diagnostics router (RFC-001).
"""
from __future__ import annotations

from fastapi import APIRouter

from services.integration_health_service import get_integration_health

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/integrations")
async def integration_health():
    """Return DB, Redis, Schwab OAuth 7-day token countdown, Polygon/FMP quota, and Celery worker heartbeat."""
    return await get_integration_health()

"""
fastapi_app/main.py
FastAPI application entry point.

The lifespan context manager handles asyncpg pool creation/teardown and
APScheduler start/stop so both are ready before the first request lands.
"""
from __future__ import annotations

import logging
import sys
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
import asyncpg

# Ensure backend/ and the repo root (for momentum_screener) are in sys.path.
_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REPO_ROOT = os.path.dirname(_BACKEND_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from .config import settings
from .db import create_pool, close_pool, check_db_health
from .security import extract_auth_identity, requires_http_auth

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup → yield → shutdown. Periodic jobs are unified in celery-beat."""
    log.info("[startup] Initialising asyncpg pool…")
    await create_pool()
    log.info("[startup] Starting live screener background services…")
    try:
        from services.live_screener import start_auto_persist
        start_auto_persist()
    except Exception as e:
        log.error(f"[startup] Failed to start live screener background services: {e}")
    log.info("[startup] Starting streaming price bridge…")
    try:
        from services.streaming_prices import start_streaming_bridge
        start_streaming_bridge()
    except Exception as e:
        log.error(f"[startup] Failed to start streaming price bridge: {e}")
    log.info("[startup] Starting WebSocket alert streamer…")
    try:
        from .websocket_alerts import start_redis_subscriber
        await start_redis_subscriber()
    except Exception as e:
        log.error(f"[startup] Failed to start WebSocket alert streamer: {e}")
    log.info("[startup] FastAPI app ready on port 5000")
    yield
    log.info("[shutdown] Stopping WebSocket alert streamer…")
    try:
        from .websocket_alerts import stop_redis_subscriber
        await stop_redis_subscriber()
    except Exception as e:
        log.error(f"[shutdown] Failed to stop WebSocket alert streamer: {e}")
    log.info("[shutdown] Closing asyncpg pool…")
    await close_pool()


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

app = FastAPI(
    title=settings.app_title,
    version=settings.app_version,
    description=(
        "Homma Research async API"
    ),
    lifespan=lifespan,
)

# Handle CORS origins without allowing open wildcard matching with credentials.
cors_origins = [o for o in settings.cors_origins if o != "*"]
allow_origin_regex = None

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_origin_regex=allow_origin_regex,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Requested-With", "Accept"],
)

@app.middleware("http")
async def enforce_auth_middleware(request: Request, call_next):
    client_host = request.client.host if request.client else None
    identity, supplied = extract_auth_identity(
        request.headers, request.query_params, client_host
    )
    if identity is not None:
        request.state.auth_subject = identity.subject
        request.state.auth_method = identity.method
    elif requires_http_auth(request.method, request.url.path):
        status_code = 403 if supplied else 401
        detail = "Invalid authentication credentials" if supplied else "Authentication required"
        headers = {"WWW-Authenticate": "Bearer"} if status_code == 401 else None
        return JSONResponse(status_code=status_code, content={"detail": detail}, headers=headers)
    return await call_next(request)

@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    client_host = request.client.host if request.client else None
    forwarded_https = (
        client_host in settings.trusted_proxy_ips
        and request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    is_https = request.url.scheme == "https" or forwarded_https
    if is_https:
        response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains; preload"
    response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "origin-when-cross-origin"
    return response

# ---------------------------------------------------------------------------
# Built-in routes
# ---------------------------------------------------------------------------

@app.get("/health", tags=["meta"])
async def health():
    """Liveness + DB connectivity check — uses pool-based check_db_health."""
    db_ok = await check_db_health()
    return {
        "status": "ok" if db_ok else "degraded",
        "db": "ok" if db_ok else "unreachable",
        "version": settings.app_version,
    }


@app.get("/", tags=["meta"])
async def root():
    return {"message": "Homma Research FastAPI — see /docs"}


# ---------------------------------------------------------------------------
# Router registration
# ---------------------------------------------------------------------------

# Phase 2 routers
from .routers import gainers, market
app.include_router(gainers.router, prefix="/api")
app.include_router(market.router,  prefix="/api")

# Phase 3 routers
from .routers import charts, watchlist, observations, continuation
app.include_router(charts.router,       prefix="/api")
app.include_router(watchlist.router,    prefix="/api")
app.include_router(observations.router, prefix="/api")
app.include_router(continuation.router, prefix="/api")

# Lightweight live-screener-backed read endpoints for chart components.
from .routers import chart as chart_router
app.include_router(chart_router.router, prefix="/api")

from .routers import analysis, alerts, strategies, rss, alert_config, rundown, ts_alerts, health
from .routers import market_data
app.include_router(analysis.router, prefix="/api")
app.include_router(alerts.router, prefix="/api")
app.include_router(market_data.router)
app.include_router(strategies.router, prefix="/api")
app.include_router(rss.router, prefix="/api")
app.include_router(alert_config.router, prefix="/api")
app.include_router(rundown.router, prefix="/api")
app.include_router(ts_alerts.router, prefix="/api")
app.include_router(health.router, prefix="/api")

# WebSocket alert streaming
from .websocket_alerts import router as ws_router
app.include_router(ws_router)

# Serve static storage files (charts, screenshots) behind auth + allowlist + path traversal check
_storage_root = os.path.realpath(os.path.dirname(settings.storage_path))
_ALLOWED_STORAGE_SUBDIRS = frozenset({"charts", "screenshots"})
_ALLOWED_STORAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".svg", ".pdf"})


@app.get("/storage/{file_path:path}", tags=["storage"])
async def serve_storage_file(file_path: str):
    """Serve chart/screenshot artifacts only after auth middleware passes."""
    if not os.path.exists(_storage_root):
        raise HTTPException(status_code=404, detail="Storage not available")
    rel_parts = [p for p in file_path.replace("\\", "/").split("/") if p]
    if not rel_parts or rel_parts[0] not in _ALLOWED_STORAGE_SUBDIRS:
        raise HTTPException(status_code=403, detail="Invalid storage path")
    candidate = os.path.realpath(os.path.join(_storage_root, *rel_parts))
    allowed_dir = os.path.realpath(os.path.join(_storage_root, rel_parts[0]))
    if not candidate.startswith(allowed_dir + os.sep):
        raise HTTPException(status_code=403, detail="Invalid storage path")
    _, ext = os.path.splitext(candidate)
    if ext.lower() not in _ALLOWED_STORAGE_EXTENSIONS:
        raise HTTPException(status_code=403, detail="Disallowed file type")
    if not os.path.isfile(candidate):
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(candidate)

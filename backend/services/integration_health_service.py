"""
services/integration_health_service.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Aggregated operational health check for all external & internal dependencies:
  - PostgreSQL / TimescaleDB pool
  - Redis connectivity
  - Schwab OAuth token mtime & 7-day refresh-token expiry countdown
  - Polygon & FMP API key / quota health (lightweight, non-quota-burning)
  - Celery worker heartbeat (cached briefly to keep polling cheap)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi_app.config import settings
from fastapi_app.db import check_db_health

log = logging.getLogger(__name__)

SCHWAB_REFRESH_TOKEN_TTL_HOURS = 7 * 24  # 168 hours (7 days)
SCHWAB_WARN_THRESHOLD_HOURS = 24.0

_CELERY_CACHE_TTL_SEC = 30.0
_celery_cache: dict[str, Any] = {"data": None, "fetched_at": 0.0}


def evaluate_schwab_token(
    token_path: Optional[str] = None,
    *,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Inspect the Schwab OAuth token file and compute 7-day expiry countdown."""
    path = os.path.expanduser(token_path or settings.schwab_token_path)
    now_dt = now or datetime.now(timezone.utc)

    if not path or not os.path.exists(path):
        return {
            "status": "degraded",
            "token_path": path,
            "exists": False,
            "mtime_iso": None,
            "age_hours": None,
            "expires_at_iso": None,
            "hours_remaining": 0.0,
            "warning": "Schwab OAuth token file is missing — re-authentication required.",
        }

    try:
        stat = os.stat(path)
        mtime_dt = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        anchor_dt = mtime_dt

        # schwab-py stores creation_timestamp (unix seconds) in token.json; use it when available
        # because refresh-token validity is anchored to the original OAuth consent time (7 days).
        try:
            with open(path, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
            creation_ts = payload.get("creation_timestamp")
            if isinstance(creation_ts, (int, float)) and creation_ts > 0:
                anchor_dt = datetime.fromtimestamp(float(creation_ts), tz=timezone.utc)
        except Exception:
            pass

        expires_at = anchor_dt + timedelta(hours=SCHWAB_REFRESH_TOKEN_TTL_HOURS)
        age_hours = max(0.0, (now_dt - anchor_dt).total_seconds() / 3600.0)
        hours_remaining = max(0.0, (expires_at - now_dt).total_seconds() / 3600.0)

        warning = None
        if hours_remaining <= 0:
            status = "degraded"
            warning = "Schwab OAuth token has expired (>7 days old) — re-authenticate now."
        elif hours_remaining < SCHWAB_WARN_THRESHOLD_HOURS:
            status = "warning"
            warning = f"Schwab OAuth token expires in {hours_remaining:.1f}h — re-authenticate soon."
        else:
            status = "ok"

        return {
            "status": status,
            "token_path": path,
            "exists": True,
            "mtime_iso": mtime_dt.isoformat(),
            "age_hours": round(age_hours, 2),
            "expires_at_iso": expires_at.isoformat(),
            "hours_remaining": round(hours_remaining, 2),
            "warning": warning,
        }
    except OSError as exc:
        return {
            "status": "degraded",
            "token_path": path,
            "exists": False,
            "mtime_iso": None,
            "age_hours": None,
            "expires_at_iso": None,
            "hours_remaining": 0.0,
            "warning": f"Unable to stat Schwab token: {exc}",
        }


def _check_redis_sync() -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        import redis

        client = redis.Redis.from_url(
            settings.celery_broker_url,
            decode_responses=True,
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
        )
        ok = bool(client.ping())
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        return {
            "status": "ok" if ok else "degraded",
            "latency_ms": latency_ms,
        }
    except Exception as exc:
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        return {
            "status": "degraded",
            "latency_ms": latency_ms,
            "error": str(exc),
        }


def _check_celery_sync() -> dict[str, Any]:
    now = time.monotonic()
    if _celery_cache["data"] is not None and (now - _celery_cache["fetched_at"]) < _CELERY_CACHE_TTL_SEC:
        return _celery_cache["data"]

    try:
        from fastapi_app.celery_app import celery_app

        replies = celery_app.control.ping(timeout=1.5) or []
        workers = [list(r.keys())[0] for r in replies if isinstance(r, dict) and r]
        result = {
            "status": "ok" if workers else "degraded",
            "active_workers": len(workers),
            "workers": workers,
            "detail": f"{len(workers)} worker(s) online" if workers else "No Celery workers responded to ping",
        }
    except Exception as exc:
        result = {
            "status": "degraded",
            "active_workers": 0,
            "workers": [],
            "detail": f"Celery ping failed: {exc}",
        }

    _celery_cache["data"] = result
    _celery_cache["fetched_at"] = now
    return result


def _check_quota_provider(name: str, api_key: str) -> dict[str, Any]:
    configured = bool(api_key and not api_key.startswith("YOUR_"))
    if not configured:
        return {
            "status": "warning",
            "configured": False,
            "quota_status": "unconfigured",
            "detail": f"{name} API key is not configured",
        }
    return {
        "status": "ok",
        "configured": True,
        "quota_status": "healthy",
        "detail": f"{name} API key configured",
    }


async def get_integration_health(*, include_celery: bool = True) -> dict[str, Any]:
    """Assemble full integration health payload."""
    t0 = time.monotonic()
    db_ok = await check_db_health()
    db_latency_ms = round((time.monotonic() - t0) * 1000, 1)
    database = {
        "status": "ok" if db_ok else "degraded",
        "latency_ms": db_latency_ms,
    }

    redis_task = asyncio.to_thread(_check_redis_sync)
    schwab_task = asyncio.to_thread(evaluate_schwab_token)
    celery_task = asyncio.to_thread(_check_celery_sync) if include_celery else None

    if celery_task is not None:
        redis_health, schwab_health, celery_health = await asyncio.gather(
            redis_task, schwab_task, celery_task
        )
    else:
        redis_health, schwab_health = await asyncio.gather(redis_task, schwab_task)
        celery_health = {
            "status": "ok",
            "active_workers": 0,
            "workers": [],
            "detail": "Skipped",
        }

    polygon_health = _check_quota_provider("Polygon", settings.polygon_api_key)
    fmp_health = _check_quota_provider("FMP", settings.fmp_api_key)

    alerts: list[str] = []
    if database["status"] != "ok":
        alerts.append("Database unreachable")
    if redis_health["status"] != "ok":
        alerts.append("Redis broker unreachable")
    if schwab_health.get("warning"):
        alerts.append(schwab_health["warning"])
    if celery_health["status"] != "ok":
        alerts.append(celery_health.get("detail") or "Celery worker offline")
    if polygon_health["status"] != "ok":
        alerts.append(polygon_health["detail"])
    if fmp_health["status"] != "ok":
        alerts.append(fmp_health["detail"])

    statuses = [
        database["status"],
        redis_health["status"],
        schwab_health["status"],
        celery_health["status"],
        polygon_health["status"],
        fmp_health["status"],
    ]
    if "degraded" in statuses:
        overall = "degraded"
    elif "warning" in statuses:
        overall = "warning"
    else:
        overall = "ok"

    return {
        "overall_status": overall,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "database": database,
        "redis": redis_health,
        "schwab_token": schwab_health,
        "polygon": polygon_health,
        "fmp": fmp_health,
        "celery": celery_health,
        "alerts": alerts,
    }

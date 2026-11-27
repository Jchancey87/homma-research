"""
services/alert_config_service.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Caching service wrapper around db/alert_config.py CRUD.
Caches settings in-memory with a 30-second TTL.
"""
from __future__ import annotations

import time
import json
import logging
import asyncpg
from fastapi_app.db.alert_config import (
    fetch_alert_configs,
    fetch_global_alert_config,
    set_alerts_disabled_in_db,
    update_alert_config,
    fetch_alert_scoring_configs,
    update_alert_scoring_config
)
from services.redis_cache import aset_json, get_json, set_json

log = logging.getLogger(__name__)

ALERTS_DISABLED_REDIS_KEY = "alerts:disabled"
ALERTS_DISABLED_REDIS_TTL = 300

# Keep legacy methods for backward compatibility
_config_cache: dict | None = None
_config_cache_time: float = 0.0
_TTL: float = 30.0


async def _mirror_alerts_disabled_redis(disabled: bool) -> None:
    try:
        await aset_json(
            ALERTS_DISABLED_REDIS_KEY,
            {"disabled": bool(disabled)},
            ttl_seconds=ALERTS_DISABLED_REDIS_TTL,
        )
    except Exception as exc:
        log.debug("[alert_config_service] Redis mirror failed: %s", exc)


async def get_global_alert_config(conn: asyncpg.Connection) -> dict:
    """Fetch full global alert configuration and mirror alerts_disabled to Redis."""
    cfg = await fetch_global_alert_config(conn)
    await _mirror_alerts_disabled_redis(bool(cfg.get("alerts_disabled", True)))
    return cfg


async def set_alerts_disabled(conn: asyncpg.Connection, disabled: bool) -> dict:
    """Persist alerts_disabled in DB, update local cache, and mirror to Redis."""
    flag = bool(disabled)
    ok = await set_alerts_disabled_in_db(conn, flag)
    if not ok:
        raise RuntimeError("Failed to persist alerts_disabled setting")
    if _config_cache is not None:
        _config_cache["alerts_disabled"] = flag
    await _mirror_alerts_disabled_redis(flag)
    return {"alerts_disabled": flag}


def get_alerts_disabled_runtime_override() -> bool | None:
    """Synchronous runtime reader checking Redis first, then Postgres."""
    try:
        cached = get_json(ALERTS_DISABLED_REDIS_KEY)
        if isinstance(cached, dict) and isinstance(cached.get("disabled"), bool):
            return cached["disabled"]
    except Exception:
        pass

    try:
        from database import get_connection
        with get_connection() as conn:
            cur = conn.execute(
                "SELECT value->>'alerts_disabled' AS alerts_disabled FROM alert_configs WHERE key = 'global_config'"
            )
            row = cur.fetchone()
        if row:
            raw = row["alerts_disabled"] if isinstance(row, dict) else row[0]
            if isinstance(raw, str):
                lowered = raw.strip().lower()
                if lowered in ("true", "false"):
                    parsed = lowered == "true"
                    set_json(
                        ALERTS_DISABLED_REDIS_KEY,
                        {"disabled": parsed},
                        ttl_seconds=ALERTS_DISABLED_REDIS_TTL,
                    )
                    return parsed
    except Exception as exc:
        log.debug("[alert_config_service] Sync kill-switch lookup skipped: %s", exc)
    return None

async def get_cached_alert_config(conn: asyncpg.Connection, key: str = "global_config") -> dict:
    """Fetch configuration, caching it in memory with a 30-second TTL."""
    global _config_cache, _config_cache_time
    now = time.time()
    if _config_cache is None or (now - _config_cache_time) > _TTL:
        scoring = await fetch_alert_scoring_configs(conn)
        configs = await fetch_alert_configs(conn)
        
        # Re-construct the global_config dict format
        enabled = {}
        global_config = {}
        for c in configs:
            at = c["alert_type"]
            enabled[at] = c["enabled"]
            global_config[f"rvol_min_{at}"] = c["rvol_min"]
            global_config[f"cooldown_mins_{at}"] = c["cooldown_mins"]
            
        global_config["enabled_alerts"] = enabled
        for k, v in scoring.items():
            global_config[k] = v
            
        _config_cache = global_config
        _config_cache_time = now
        log.debug("[alert_config_service] Configuration cache refreshed.")
    return _config_cache

async def save_alert_config(conn: asyncpg.Connection, value: dict, key: str = "global_config") -> bool:
    """Save configuration to the DB and update the in-memory cache."""
    payload = dict(value)
    has_kill_switch = "alerts_disabled" in payload
    if has_kill_switch:
        payload["alerts_disabled"] = bool(payload["alerts_disabled"])
    value_json = json.dumps(payload)
    status = await conn.execute(
        """
        INSERT INTO alert_configs (key, value, updated_at)
        VALUES ($1, $2::jsonb, NOW())
        ON CONFLICT (key) DO UPDATE
        SET value = EXCLUDED.value, updated_at = NOW()
        """,
        key, value_json
    )
    global _config_cache, _config_cache_time
    if status in ("INSERT 0 1", "UPDATE 1"):
        _config_cache = payload
        _config_cache_time = time.time()
        if has_kill_switch:
            await _mirror_alerts_disabled_redis(payload["alerts_disabled"])
        log.info("[alert_config_service] Configuration saved and cache updated.")
        return True
    else:
        log.error("[alert_config_service] Failed to save configuration to database.")
        return False


# New class-based service for test suite compatibility
class AlertConfigService:
    def __init__(self, db_pool):
        self.db_pool = db_pool
        self._scoring_cache = None
        self._configs_cache = None
        self._last_scoring_fetch = 0.0
        self._last_configs_fetch = 0.0
        self._ttl = 30.0

    async def _load_config_from_db(self):
        """Query DB to load configurations."""
        async with self.db_pool.acquire() as conn:
            configs = await fetch_alert_configs(conn)
            scoring = await fetch_alert_scoring_configs(conn)
            return configs, scoring

    async def get_scoring_configs(self) -> dict:
        now = time.time()
        if self._scoring_cache is None or (now - self._last_scoring_fetch) > self._ttl:
            configs, scoring = await self._load_config_from_db()
            self._scoring_cache = scoring
            self._configs_cache = configs
            self._last_scoring_fetch = now
            self._last_configs_fetch = now
        return self._scoring_cache

    async def get_alert_configs(self) -> list[dict]:
        now = time.time()
        if self._configs_cache is None or (now - self._last_configs_fetch) > self._ttl:
            configs, scoring = await self._load_config_from_db()
            self._scoring_cache = scoring
            self._configs_cache = configs
            self._last_scoring_fetch = now
            self._last_configs_fetch = now
        return self._configs_cache

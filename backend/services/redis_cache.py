"""
backend/services/redis_cache.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Shared sync & async Redis JSON cache + Pub/Sub publisher with a bounded
in-memory TTL fallback when Redis is unavailable (e.g. unit tests or outage).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Dict, Optional, Tuple

log = logging.getLogger(__name__)

_FALLBACK_MAX_ENTRIES = 512
_fallback_lock = threading.Lock()
# {key: (expires_at_monotonic, json_str)}
_fallback_store: Dict[str, Tuple[float, str]] = {}

_sync_client = None
_sync_client_lock = threading.Lock()
_sync_disabled_until = 0.0

_async_client = None
_async_disabled_until = 0.0
_REDIS_RETRY_COOLDOWN = 30.0


def get_redis_url() -> str:
    env_url = os.getenv("REDIS_URL", "").strip()
    if env_url:
        return env_url
    try:
        from fastapi_app.config import settings
        return settings.celery_broker_url
    except Exception:
        return "redis://127.0.0.1:6379/0"


def _evict_expired_locked(now: float) -> None:
    expired = [k for k, (exp, _) in _fallback_store.items() if exp <= now]
    for k in expired:
        _fallback_store.pop(k, None)
    if len(_fallback_store) > _FALLBACK_MAX_ENTRIES:
        # Evict earliest-expiring keys first
        overflow = len(_fallback_store) - _FALLBACK_MAX_ENTRIES
        oldest = sorted(_fallback_store.items(), key=lambda kv: kv[1][0])[:overflow]
        for k, _ in oldest:
            _fallback_store.pop(k, None)


def _fallback_get(key: str) -> Optional[Any]:
    now = time.monotonic()
    with _fallback_lock:
        entry = _fallback_store.get(key)
        if entry is None:
            return None
        exp, raw = entry
        if exp <= now:
            _fallback_store.pop(key, None)
            return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def _fallback_set(key: str, value: Any, ttl_seconds: int) -> None:
    now = time.monotonic()
    raw = json.dumps(value, default=str)
    with _fallback_lock:
        _fallback_store[key] = (now + max(1, ttl_seconds), raw)
        _evict_expired_locked(now)


def _fallback_delete(key: str) -> None:
    with _fallback_lock:
        _fallback_store.pop(key, None)


def clear_fallback_cache(prefix: Optional[str] = None) -> None:
    with _fallback_lock:
        if prefix is None:
            _fallback_store.clear()
        else:
            for k in [k for k in _fallback_store if k.startswith(prefix)]:
                _fallback_store.pop(k, None)


# ── Sync Redis API ──────────────────────────────────────────────────────────

def _get_sync_redis():
    global _sync_client, _sync_disabled_until
    now = time.monotonic()
    if now < _sync_disabled_until:
        return None
    with _sync_client_lock:
        if _sync_client is None:
            try:
                import redis as sync_redis
                _sync_client = sync_redis.from_url(
                    get_redis_url(),
                    decode_responses=True,
                    socket_connect_timeout=0.5,
                    socket_timeout=1.0,
                )
            except Exception as exc:
                log.debug("[redis_cache] sync client init failed: %s", exc)
                _sync_disabled_until = now + _REDIS_RETRY_COOLDOWN
                return None
        return _sync_client


def get_json(key: str) -> Optional[Any]:
    global _sync_disabled_until
    client = _get_sync_redis()
    if client is not None:
        try:
            raw = client.get(key)
            if raw is not None:
                return json.loads(raw)
            return None
        except Exception as exc:
            log.debug("[redis_cache] sync GET failed for %s: %s", key, exc)
            _sync_disabled_until = time.monotonic() + _REDIS_RETRY_COOLDOWN
    return _fallback_get(key)


def set_json(key: str, value: Any, ttl_seconds: int) -> None:
    global _sync_disabled_until
    ttl = max(1, int(ttl_seconds))
    client = _get_sync_redis()
    if client is not None:
        try:
            client.setex(key, ttl, json.dumps(value, default=str))
            return
        except Exception as exc:
            log.debug("[redis_cache] sync SETEX failed for %s: %s", key, exc)
            _sync_disabled_until = time.monotonic() + _REDIS_RETRY_COOLDOWN
    _fallback_set(key, value, ttl)


def delete_key(key: str) -> None:
    _fallback_delete(key)
    client = _get_sync_redis()
    if client is not None:
        try:
            client.delete(key)
        except Exception:
            pass


def delete_prefix(prefix: str) -> None:
    clear_fallback_cache(prefix)
    client = _get_sync_redis()
    if client is not None:
        try:
            keys = list(client.scan_iter(match=f"{prefix}*", count=200))
            if keys:
                client.delete(*keys)
        except Exception:
            pass


def publish_event(channel: str, payload: dict) -> bool:
    """Publish a JSON event to a Redis Pub/Sub channel (best-effort, non-fatal)."""
    global _sync_disabled_until
    client = _get_sync_redis()
    if client is None:
        return False
    try:
        client.publish(channel, json.dumps(payload, default=str))
        return True
    except Exception as exc:
        log.debug("[redis_cache] sync PUBLISH failed on %s: %s", channel, exc)
        _sync_disabled_until = time.monotonic() + _REDIS_RETRY_COOLDOWN
        return False


# ── Async Redis API ─────────────────────────────────────────────────────────

async def _get_async_redis():
    global _async_client, _async_disabled_until
    now = time.monotonic()
    if now < _async_disabled_until:
        return None
    if _async_client is None:
        try:
            import redis.asyncio as aioredis
            _async_client = aioredis.from_url(
                get_redis_url(),
                decode_responses=True,
                socket_connect_timeout=0.5,
                socket_timeout=1.0,
            )
        except Exception as exc:
            log.debug("[redis_cache] async client init failed: %s", exc)
            _async_disabled_until = now + _REDIS_RETRY_COOLDOWN
            return None
    return _async_client


async def aget_json(key: str) -> Optional[Any]:
    global _async_disabled_until
    client = await _get_async_redis()
    if client is not None:
        try:
            raw = await client.get(key)
            if raw is not None:
                return json.loads(raw)
            return None
        except Exception as exc:
            log.debug("[redis_cache] async GET failed for %s: %s", key, exc)
            _async_disabled_until = time.monotonic() + _REDIS_RETRY_COOLDOWN
    return _fallback_get(key)


async def aset_json(key: str, value: Any, ttl_seconds: int) -> None:
    global _async_disabled_until
    ttl = max(1, int(ttl_seconds))
    client = await _get_async_redis()
    if client is not None:
        try:
            await client.setex(key, ttl, json.dumps(value, default=str))
            return
        except Exception as exc:
            log.debug("[redis_cache] async SETEX failed for %s: %s", key, exc)
            _async_disabled_until = time.monotonic() + _REDIS_RETRY_COOLDOWN
    _fallback_set(key, value, ttl)


async def adelete_key(key: str) -> None:
    _fallback_delete(key)
    client = await _get_async_redis()
    if client is not None:
        try:
            await client.delete(key)
        except Exception:
            pass


async def apublish_event(channel: str, payload: dict) -> bool:
    """Publish a JSON event asynchronously to a Redis Pub/Sub channel (best-effort)."""
    global _async_disabled_until
    client = await _get_async_redis()
    if client is None:
        return False
    try:
        await client.publish(channel, json.dumps(payload, default=str))
        return True
    except Exception as exc:
        log.debug("[redis_cache] async PUBLISH failed on %s: %s", channel, exc)
        _async_disabled_until = time.monotonic() + _REDIS_RETRY_COOLDOWN
        return False

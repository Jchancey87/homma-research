"""
fastapi_app/rate_limit.py
~~~~~~~~~~~~~~~~~~~~~~~~~
Redis-backed rate limiting for LLM endpoints and ``force=true`` refresh caps.

Falls back cleanly to an in-process sliding/fixed window counter when Redis is
unreachable so rate limits remain enforced in tests and degraded environments.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException, Request

from .config import settings

log = logging.getLogger(__name__)


class LLMBudgetExceededError(RuntimeError):
    """Raised when the configured daily LLM token budget has been exhausted."""


_redis_client = None
_redis_init_attempted = False
_redis_lock = threading.Lock()

# In-memory fallback store: key -> (count, expires_at_monotonic)
_mem_store: dict[str, tuple[int, float]] = {}
_mem_lock = threading.Lock()


def _get_redis():
    """Lazily initialise a short-timeout synchronous Redis client."""
    global _redis_client, _redis_init_attempted
    if _redis_init_attempted:
        return _redis_client
    with _redis_lock:
        if _redis_init_attempted:
            return _redis_client
        _redis_init_attempted = True
        try:
            import redis

            client = redis.Redis.from_url(
                settings.celery_broker_url,
                decode_responses=True,
                socket_connect_timeout=0.5,
                socket_timeout=0.5,
            )
            client.ping()
            _redis_client = client
        except Exception as exc:
            log.debug("[rate_limit] Redis unavailable, using in-memory fallback: %s", exc)
            _redis_client = None
    return _redis_client


def reset_rate_limit_state() -> None:
    """Clear in-memory counters (used by unit tests)."""
    with _mem_lock:
        _mem_store.clear()


def _increment_window(key: str, window_seconds: int, amount: int = 1) -> tuple[int, int]:
    """Increment counter for ``key`` by ``amount`` within ``window_seconds``.

    Returns ``(current_count, ttl_remaining_seconds)``.
    """
    client = _get_redis()
    if client is not None:
        try:
            pipe = client.pipeline()
            pipe.incrby(key, amount)
            pipe.ttl(key)
            count, ttl = pipe.execute()
            if ttl is None or ttl < 0:
                client.expire(key, window_seconds)
                ttl = window_seconds
            return int(count), max(1, int(ttl))
        except Exception as exc:
            log.debug("[rate_limit] Redis error, falling back to memory: %s", exc)

    now = time.monotonic()
    with _mem_lock:
        # Opportunistic cleanup of expired keys
        if len(_mem_store) > 2048:
            expired = [k for k, (_, exp) in _mem_store.items() if exp <= now]
            for k in expired:
                _mem_store.pop(k, None)

        entry = _mem_store.get(key)
        if entry is None or entry[1] <= now:
            exp = now + window_seconds
            _mem_store[key] = (amount, exp)
            return amount, window_seconds

        new_count = entry[0] + amount
        _mem_store[key] = (new_count, entry[1])
        return new_count, max(1, int(entry[1] - now))


def _read_window(key: str) -> int:
    """Read current counter value for ``key`` without modifying it."""
    client = _get_redis()
    if client is not None:
        try:
            raw = client.get(key)
            return int(raw) if raw is not None else 0
        except Exception as exc:
            log.debug("[rate_limit] Redis read error, falling back to memory: %s", exc)

    now = time.monotonic()
    with _mem_lock:
        entry = _mem_store.get(key)
        if entry is None or entry[1] <= now:
            return 0
        return int(entry[0])


def _daily_token_key() -> str:
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return f"rl:llm:tokens:{day}"


def get_daily_token_usage() -> int:
    """Return total LLM tokens recorded for the current UTC day."""
    return _read_window(_daily_token_key())


def record_llm_token_usage(tokens: int) -> int:
    """Add ``tokens`` to the current UTC day's LLM token counter."""
    if tokens <= 0:
        return get_daily_token_usage()
    total, _ = _increment_window(_daily_token_key(), 86400, amount=int(tokens))
    return total


def check_daily_token_budget() -> None:
    """Raise LLMBudgetExceededError if daily LLM token budget is exhausted."""
    budget = getattr(settings, "llm_daily_token_budget", 0)
    if budget <= 0:
        return
    used = get_daily_token_usage()
    if used >= budget:
        raise LLMBudgetExceededError(
            f"Daily LLM token budget exceeded ({used:,}/{budget:,} tokens used today)."
        )


def _client_identifier(request: Optional[Request]) -> str:
    if request is None:
        return "anonymous"
    user = getattr(request.state, "auth_subject", None)
    if user:
        return f"user:{user}"
    peer_host = request.client.host if request.client else None
    if peer_host and peer_host in settings.trusted_proxy_ips:
        fwd = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        if fwd:
            return f"ip:{fwd}"
    if peer_host:
        return f"ip:{peer_host}"
    return "anonymous"


def enforce_llm_rate_limit(
    request: Optional[Request],
    endpoint_key: str,
    *,
    ticker: Optional[str] = None,
    force: bool = False,
) -> None:
    """Enforce per-minute LLM rate limit, daily token budget, and optional ``force=true`` per-ticker hourly cap.

    Raises HTTP 429 with ``Retry-After`` header when exceeded.
    """
    try:
        check_daily_token_budget()
    except LLMBudgetExceededError as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={"Retry-After": "3600"},
        )

    ident = _client_identifier(request)

    per_min_limit = settings.llm_rate_limit_per_min
    if per_min_limit > 0:
        min_key = f"rl:llm:min:{ident}"
        count, ttl = _increment_window(min_key, 60)
        if count > per_min_limit:
            raise HTTPException(
                status_code=429,
                detail=(
                    f"LLM rate limit exceeded ({per_min_limit} requests/min). "
                    f"Retry in {ttl}s."
                ),
                headers={"Retry-After": str(ttl)},
            )

    if force:
        force_cap = settings.llm_force_cap_per_ticker_hour
        if force_cap > 0:
            sym = (ticker or endpoint_key).strip().upper() or "GLOBAL"
            force_key = f"rl:llm:force:{endpoint_key}:{sym}"
            count, ttl = _increment_window(force_key, 3600)
            if count > force_cap:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        f"Force-refresh cap exceeded for {sym} "
                        f"({force_cap} forced refreshes/hour). Retry in {ttl}s."
                    ),
                    headers={"Retry-After": str(ttl)},
                )

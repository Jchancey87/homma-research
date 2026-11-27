"""
fastapi_app/db/core.py
Async database layer built on asyncpg.

Provides:
  - lifespan helpers (create_pool / close_pool) called by main.py
  - get_db() — FastAPI dependency that yields a connection from the pool
  - row_to_dict() / rows_to_list() — asyncpg Record → plain dict helpers
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import AsyncGenerator, Optional, Union

import asyncpg

from fastapi_app.config import settings

log = logging.getLogger(__name__)

# Module-level pool reference — set during app startup, cleared on shutdown.
_pool: asyncpg.Pool | None = None


# ---------------------------------------------------------------------------
# Pool lifecycle
# ---------------------------------------------------------------------------

def _redact_dsn(dsn: str) -> str:
    """Mask password in DSN before writing to logs."""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(dsn)
    if parts.password:
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
        user = parts.username or ""
        netloc = f"{user}:***@{host}{port}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    return dsn


async def create_pool() -> None:
    """Create the asyncpg connection pool.  Call once at startup."""
    global _pool
    log.info("[db] Creating asyncpg pool → %s (ssl=%s)", _redact_dsn(settings.asyncpg_dsn), settings.asyncpg_ssl)
    _pool = await asyncpg.create_pool(
        dsn=settings.asyncpg_dsn,
        ssl=settings.asyncpg_ssl,
        min_size=2,
        max_size=10,
        command_timeout=30,
    )
    log.info("[db] Pool ready (%s min / %s max connections)", 2, 10)


async def close_pool() -> None:
    """Gracefully close the pool.  Call once at shutdown."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        log.info("[db] Pool closed")


def get_pool() -> asyncpg.Pool:
    """Return the active pool, raising RuntimeError if not initialised."""
    if _pool is None:
        raise RuntimeError("Database pool has not been initialised.  "
                           "Did lifespan / startup run?")
    return _pool


# ---------------------------------------------------------------------------
# FastAPI dependency
# ---------------------------------------------------------------------------

async def get_db() -> AsyncGenerator[asyncpg.Connection, None]:
    """
    Yield a connection from the pool.

    Usage in a route::

        @router.get("/example")
        async def example(db: asyncpg.Connection = Depends(get_db)):
            return await db.fetch("SELECT 1")
    """
    async with get_pool().acquire() as conn:
        yield conn


# ---------------------------------------------------------------------------
# Row helpers
# ---------------------------------------------------------------------------

def row_to_dict(record: asyncpg.Record | None) -> dict | None:
    """Convert a single asyncpg Record to a plain dict (or None)."""
    return dict(record) if record is not None else None


def rows_to_list(records: list[asyncpg.Record]) -> list[dict]:
    """Convert a list of asyncpg Records to a list of plain dicts."""
    return [dict(r) for r in records]


def coerce_date(value: Optional[Union[str, date, datetime]]) -> Optional[date]:
    """Coerce YYYY-MM-DD strings, datetimes, or dates into a ``datetime.date`` for asyncpg DATE columns."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    if not s:
        return None
    return date.fromisoformat(s[:10])


# ---------------------------------------------------------------------------
# Health helper
# ---------------------------------------------------------------------------

async def check_db_health() -> bool:
    """Return True if the pool can execute a trivial query."""
    try:
        async with get_pool().acquire() as conn:
            await conn.fetchval("SELECT 1")
        return True
    except Exception as exc:
        log.warning("[db] Health check failed: %s", exc)
        return False

"""
services/maintenance_service.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Scheduled database maintenance & operational hygiene:
  - Prune rss_feed_pool rows older than 30 days
  - Prune terminal llm_jobs rows older than 90 days
  - Reap llm_jobs stuck in 'pending'/'running' for >5 minutes to 'error'
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import asyncpg

log = logging.getLogger(__name__)


def _parse_affected_count(status_tag: str | None) -> int:
    """Extract row count from asyncpg command tag (e.g. 'DELETE 42' / 'UPDATE 3')."""
    if not status_tag:
        return 0
    parts = status_tag.strip().split()
    if parts and parts[-1].isdigit():
        return int(parts[-1])
    return 0


async def prune_rss_feed_pool(
    conn: asyncpg.Connection,
    *,
    retention_days: int = 30,
) -> int:
    """Delete rss_feed_pool rows older than ``retention_days``."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    result = await conn.execute(
        "DELETE FROM rss_feed_pool WHERE created_at < $1",
        cutoff,
    )
    deleted = _parse_affected_count(result)
    log.info("[maintenance] Pruned %d rss_feed_pool rows older than %dd", deleted, retention_days)
    return deleted


async def prune_llm_jobs(
    conn: asyncpg.Connection,
    *,
    retention_days: int = 90,
) -> int:
    """Delete terminal ('done'/'error') llm_jobs rows older than ``retention_days``."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    result = await conn.execute(
        """
        DELETE FROM llm_jobs
        WHERE status IN ('done', 'error')
          AND COALESCE(updated_at, created_at) < $1
        """,
        cutoff,
    )
    deleted = _parse_affected_count(result)
    log.info("[maintenance] Pruned %d terminal llm_jobs rows older than %dd", deleted, retention_days)
    return deleted


async def reap_stuck_llm_jobs(
    conn: asyncpg.Connection,
    *,
    timeout_minutes: int = 5,
) -> int:
    """Mark llm_jobs stuck in 'pending' or 'running' longer than ``timeout_minutes`` as 'error'."""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=timeout_minutes)
    reason = f"Watchdog timeout: job stuck in pending/running for >{timeout_minutes} minutes"
    result = await conn.execute(
        """
        UPDATE llm_jobs
        SET status = 'error',
            output = COALESCE(NULLIF(output, ''), $1),
            updated_at = $2
        WHERE status IN ('pending', 'running')
          AND COALESCE(updated_at, created_at) < $3
        """,
        reason,
        now,
        cutoff,
    )
    reaped = _parse_affected_count(result)
    if reaped > 0:
        log.warning("[maintenance] Reaped %d stuck llm_jobs (>%dm)", reaped, timeout_minutes)
    return reaped


async def run_retention_pruning(
    conn: asyncpg.Connection,
    *,
    rss_days: int = 30,
    llm_days: int = 90,
) -> dict[str, int]:
    """Run all retention pruning tasks and return deleted counts."""
    rss_deleted = await prune_rss_feed_pool(conn, retention_days=rss_days)
    llm_deleted = await prune_llm_jobs(conn, retention_days=llm_days)
    return {
        "rss_feed_pool_deleted": rss_deleted,
        "llm_jobs_deleted": llm_deleted,
    }

"""
fastapi_app/tasks/scheduled_tasks.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unified Celery Beat periodic tasks (migrated from APScheduler so only ONE
scheduler — `celery-beat` — runs across PM2).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

import asyncpg

from fastapi_app.celery_app import celery_app
from fastapi_app.config import settings
from validation import EASTERN_TZ

log = logging.getLogger(__name__)


async def _run_with_asyncpg(coro_fn):
    conn = await asyncpg.connect(dsn=settings.asyncpg_dsn, ssl=settings.asyncpg_ssl)
    try:
        return await coro_fn(conn)
    finally:
        await conn.close()


@celery_app.task(name="tasks.nightly_gainer_ingest")
def nightly_gainer_ingest(target_date: str | None = None) -> dict:
    """Run fetch_gainers + write_gainers from jobs/ingest_gainers.py."""
    from jobs.ingest_gainers import fetch_gainers, write_gainers

    date_str = target_date or datetime.now(EASTERN_TZ).strftime("%Y-%m-%d")
    log.info("[beat] nightly_gainer_ingest starting for %s", date_str)
    gainers = fetch_gainers(date_str)
    if not gainers:
        log.warning("[beat] No gainers met criteria for %s", date_str)
        return {"date": date_str, "inserted": 0, "skipped": 0}
    inserted, skipped = write_gainers(gainers, date_str)
    log.info("[beat] nightly_gainer_ingest done — inserted=%d skipped=%d date=%s", inserted, skipped, date_str)
    return {"date": date_str, "inserted": inserted, "skipped": skipped}


@celery_app.task(name="tasks.expire_continuation_picks")
def expire_continuation_picks() -> dict:
    """Deactivate continuation picks older than 3 trading days."""
    async def _run(conn):
        result = await conn.execute(
            """UPDATE continuation_picks
               SET is_active = FALSE,
                   deactivated_at = NOW(),
                   deactivated_reason = 'auto-expired (>3 days)'
               WHERE is_active = TRUE
                 AND date < (CURRENT_DATE - INTERVAL '3 days')::date"""
        )
        return result.split()[-1] if result else "0"

    count = asyncio.run(_run_with_asyncpg(_run))
    log.info("[beat] expire_continuation_picks — deactivated %s rows", count)
    return {"deactivated": count}


@celery_app.task(name="tasks.nightly_alerts_backfill")
def nightly_alerts_backfill(target_date: str | None = None) -> dict:
    """Run backfill_alert_candles from jobs/backfill_alert_candles.py."""
    from jobs.backfill_alert_candles import backfill_alert_candles

    date_obj = (
        datetime.strptime(target_date, "%Y-%m-%d").date()
        if target_date
        else datetime.now(EASTERN_TZ).date()
    )
    log.info("[beat] nightly_alerts_backfill starting for %s", date_obj)
    backfill_alert_candles(date_obj)
    return {"date": str(date_obj), "status": "ok"}


@celery_app.task(name="tasks.update_continuation_performance")
def update_continuation_performance() -> dict:
    """Update continuation play multi-day performance metrics."""
    from services.continuation_performance_service import update_all_continuation_performances

    count = update_all_continuation_performances()
    log.info("[beat] update_continuation_performance done — updated %d rows", count)
    return {"updated": count}


@celery_app.task(name="tasks.daily_analysis_report")
def daily_analysis_report(target_date: str | None = None, dry_run: bool = False) -> dict:
    """Generate 8:20 PM ET daily continuation analysis report and send email."""
    from jobs.daily_analysis_report import run_report_for_date

    date_str = target_date or datetime.now(EASTERN_TZ).strftime("%Y-%m-%d")
    log.info("[beat] daily_analysis_report starting for %s", date_str)
    run_report_for_date(date_str, dry_run=dry_run)
    return {"date": date_str, "status": "ok"}


@celery_app.task(name="tasks.ingest_rss_feeds")
def ingest_rss_feeds() -> dict:
    """Ingest configured RSS feeds and auto-publish articles to curated feed."""
    from services import rss_service

    async def _run(conn):
        return await rss_service.fetch_and_ingest_feeds(conn)

    stats = asyncio.run(_run_with_asyncpg(_run))
    log.info(
        "[beat] ingest_rss_feeds done — parsed=%d, auto_approved=%d",
        stats.get("processed", 0),
        stats.get("auto_approved", 0),
    )
    return stats


@celery_app.task(name="tasks.generate_rundown_task")
def generate_rundown_task(target_date: str | None = None) -> dict:
    """Generate and cache pre-market Daily Market Rundown for the trading session."""
    from services import rundown_service

    date_obj = (
        datetime.strptime(target_date, "%Y-%m-%d").date()
        if target_date
        else datetime.now(EASTERN_TZ).date()
    )

    async def _run(conn):
        return await rundown_service.generate_and_save_rundown(conn, date_obj)

    res = asyncio.run(_run_with_asyncpg(_run))
    log.info("[beat] generate_rundown_task done — ID=%s", res.get("id"))
    return {"id": res.get("id"), "date": str(date_obj)}


@celery_app.task(name="tasks.db_retention_prune")
def db_retention_prune() -> dict:
    """Prune rss_feed_pool (>30d) and terminal llm_jobs (>90d)."""
    from services.maintenance_service import run_retention_pruning

    async def _run(conn):
        return await run_retention_pruning(conn, rss_days=30, llm_days=90)

    stats = asyncio.run(_run_with_asyncpg(_run))
    log.info("[beat] db_retention_prune done — %s", stats)
    return stats


@celery_app.task(name="tasks.llm_jobs_watchdog")
def llm_jobs_watchdog() -> dict:
    """Mark llm_jobs stuck in pending/running >5 minutes as error."""
    from services.maintenance_service import reap_stuck_llm_jobs

    async def _run(conn):
        return await reap_stuck_llm_jobs(conn, timeout_minutes=5)

    reaped = asyncio.run(_run_with_asyncpg(_run))
    if reaped:
        log.warning("[beat] llm_jobs_watchdog reaped %d stuck job(s)", reaped)
    return {"reaped": reaped}


@celery_app.task(name="tasks.premarket_pipe_dilution_scan")
def premarket_pipe_dilution_scan(limit: int = 20) -> dict:
    """Automatically scan top 20 pre-market gappers for PIPE 8-Ks, S-3 shelves, 424B5 ATMs & toxic warrants."""
    from services.dilution_scanner_service import scan_top_gappers_dilution

    res = scan_top_gappers_dilution(limit=limit, force=False)
    log.info(
        "[beat] premarket_pipe_dilution_scan done — scanned=%d flagged=%d date=%s",
        res.get("scanned", 0),
        res.get("flagged", 0),
        res.get("date"),
    )
    return {"scanned": res.get("scanned", 0), "flagged": res.get("flagged", 0), "date": res.get("date")}

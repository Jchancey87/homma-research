import os
import sys

# Ensure backend directory and repo root are in sys.path so we can import modules
_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REPO_ROOT = os.path.dirname(_BACKEND_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from celery import Celery
from celery.schedules import crontab
from fastapi_app.config import settings

celery_app = Celery(
    "homma_tasks",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=[
        "fastapi_app.tasks.llm_tasks",
        "fastapi_app.tasks.alerts",
        "fastapi_app.tasks.scheduled_tasks",
    ],
)

# Unified single scheduler: all periodic jobs run via celery-beat in America/New_York
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="America/New_York",
    enable_utc=True,
    worker_prefetch_multiplier=1,  # Heavy LLM/scraping tasks — avoid prefetch pileup
    beat_schedule={
        "enrich-watchlist-nightly": {
            "task": "tasks.enrich_watchlist_task",
            "schedule": crontab(hour=1, minute=0),  # 1:00 AM ET daily
        },
        "db-retention-prune-daily": {
            "task": "tasks.db_retention_prune",
            "schedule": crontab(hour=2, minute=30),  # 2:30 AM ET daily
        },
        "expire-continuation-picks-daily": {
            "task": "tasks.expire_continuation_picks",
            "schedule": crontab(hour=3, minute=0),  # 3:00 AM ET daily
        },
        "generate-daily-rundown-morning": {
            "task": "tasks.generate_rundown_task",
            "schedule": crontab(hour=8, minute=30, day_of_week="1-5"),  # 8:30 AM ET Mon-Fri
        },
        "premarket-pipe-dilution-scan": {
            "task": "tasks.premarket_pipe_dilution_scan",
            "schedule": crontab(minute="0,20,40", hour="6-9", day_of_week="1-5"),  # Pre-market top-20 SEC/PIPE scan
        },
        "ingest-rss-feeds-intraday": {
            "task": "tasks.ingest_rss_feeds",
            "schedule": crontab(minute="*/15", hour="9-16", day_of_week="1-5"),  # Every 15m 9-5 ET Mon-Fri
        },
        "nightly-gainer-ingest": {
            "task": "tasks.nightly_gainer_ingest",
            "schedule": crontab(hour=20, minute=5, day_of_week="1-5"),  # 8:05 PM ET Mon-Fri
        },
        "nightly-alerts-backfill": {
            "task": "tasks.nightly_alerts_backfill",
            "schedule": crontab(hour=20, minute=10, day_of_week="1-5"),  # 8:10 PM ET Mon-Fri
        },
        "update-continuation-performance": {
            "task": "tasks.update_continuation_performance",
            "schedule": crontab(hour=20, minute=15, day_of_week="1-5"),  # 8:15 PM ET Mon-Fri
        },
        "daily-analysis-report-email": {
            "task": "tasks.daily_analysis_report",
            "schedule": crontab(hour=20, minute=20, day_of_week="1-5"),  # 8:20 PM ET Mon-Fri
        },
        "llm-jobs-watchdog": {
            "task": "tasks.llm_jobs_watchdog",
            "schedule": 120.0,  # Every 2 minutes
        },
    },
)

if __name__ == "__main__":
    celery_app.start()

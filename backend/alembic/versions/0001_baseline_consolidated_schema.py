"""Baseline consolidated schema (models/schema.sql + V012-V013 + sql/ + runtime DDL).

Revision ID: 0001_baseline
Revises: None
Create Date: 2026-11-26 23:10:00
"""
from __future__ import annotations

import os
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0001_baseline"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _exec_sql_file(rel_path: str) -> None:
    full_path = os.path.join(_BACKEND_DIR, rel_path)
    if not os.path.exists(full_path):
        return
    with open(full_path, "r", encoding="utf-8") as fh:
        sql_text = fh.read().strip()
    if sql_text:
        op.execute(sa.text(sql_text))


def upgrade() -> None:
    # 1. Core schema (idempotent CREATE TABLE IF NOT EXISTS / ADD COLUMN IF NOT EXISTS)
    _exec_sql_file("models/schema.sql")

    # 2. Legacy V013 daily_rundowns table
    _exec_sql_file("models/migrations/V013__daily_rundown_table.sql")

    # 3. Runtime DDL previously executed in fastapi_app/main.py lifespan
    op.execute(
        sa.text(
            """
            CREATE TABLE IF NOT EXISTS continuation_reflections (
                id SERIAL PRIMARY KEY,
                date DATE UNIQUE NOT NULL,
                reflection_text TEXT NOT NULL,
                lessons_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
    )

    # 4. Alert system & TradeStation source columns (idempotent guards)
    op.execute(
        sa.text(
            """
            CREATE SCHEMA IF NOT EXISTS alerts;

            CREATE TABLE IF NOT EXISTS public.alert_configs (
                key VARCHAR(100) PRIMARY KEY,
                value JSONB NOT NULL,
                updated_at TIMESTAMPTZ DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS alerts.alarm_metrics (
                id               SERIAL PRIMARY KEY,
                metric_date      DATE NOT NULL,
                metric_hour      SMALLINT,
                total_alarms     INT NOT NULL DEFAULT 0,
                tier1_count      INT NOT NULL DEFAULT 0,
                tier2_count      INT NOT NULL DEFAULT 0,
                tier3_count      INT NOT NULL DEFAULT 0,
                unique_tickers   INT NOT NULL DEFAULT 0,
                chattering_count INT NOT NULL DEFAULT 0,
                peak_10min_rate  INT,
                noise_count      INT NOT NULL DEFAULT 0,
                helpful_count    INT NOT NULL DEFAULT 0,
                snr_pct          NUMERIC(5,1),
                created_at       TIMESTAMPTZ DEFAULT NOW(),
                UNIQUE(metric_date, metric_hour)
            );

            DO $$
            BEGIN
                IF to_regclass('public.screener_alerts') IS NOT NULL THEN
                    ALTER TABLE public.screener_alerts ADD COLUMN IF NOT EXISTS priority_score INTEGER DEFAULT 0;
                    ALTER TABLE public.screener_alerts ADD COLUMN IF NOT EXISTS priority_tier VARCHAR(20) DEFAULT 'Tier 3';
                    ALTER TABLE public.screener_alerts ADD COLUMN IF NOT EXISTS feedback_score VARCHAR(10) DEFAULT NULL;
                    ALTER TABLE public.screener_alerts ADD COLUMN IF NOT EXISTS feedback_notes TEXT DEFAULT NULL;
                    ALTER TABLE public.screener_alerts ADD COLUMN IF NOT EXISTS source VARCHAR(64) DEFAULT 'schwab';
                    CREATE INDEX IF NOT EXISTS idx_screener_alerts_source ON public.screener_alerts (source);
                END IF;

                IF to_regclass('public.screener_alerts_archive') IS NOT NULL THEN
                    ALTER TABLE public.screener_alerts_archive ADD COLUMN IF NOT EXISTS priority_score INTEGER DEFAULT 0;
                    ALTER TABLE public.screener_alerts_archive ADD COLUMN IF NOT EXISTS priority_tier VARCHAR(20) DEFAULT 'Tier 3';
                    ALTER TABLE public.screener_alerts_archive ADD COLUMN IF NOT EXISTS feedback_score VARCHAR(10) DEFAULT NULL;
                    ALTER TABLE public.screener_alerts_archive ADD COLUMN IF NOT EXISTS feedback_notes TEXT DEFAULT NULL;
                    ALTER TABLE public.screener_alerts_archive ADD COLUMN IF NOT EXISTS source VARCHAR(64) DEFAULT 'schwab';
                END IF;
            END $$;
            """
        )
    )


def downgrade() -> None:
    # Baseline revision is non-destructive; intentionally no-op.
    pass

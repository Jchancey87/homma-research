"""Normalize TEXT date columns to native DATE and add operational indexes.

Revision ID: 0002_normalize_dates_indexes
Revises: 0001_baseline
Create Date: 2026-11-26 23:12:00
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_normalize_dates_indexes"
down_revision: Union[str, None] = "0001_baseline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_DATE_MIGRATIONS = (
    ("daily_gainers", "date", True),
    ("continuation_picks", "date", True),
    ("observations", "date", True),
    ("research_cache", "date", False),
    ("chart_captures", "capture_date", True),
)


def upgrade() -> None:
    for table, col, not_null in _DATE_MIGRATIONS:
        op.execute(
            sa.text(
                f"""
                DO $$
                DECLARE
                    col_type TEXT;
                BEGIN
                    SELECT data_type INTO col_type
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = '{table}'
                      AND column_name = '{col}';

                    IF col_type = 'text' OR col_type = 'character varying' THEN
                        -- Clean blank strings on nullable columns before casting
                        {"UPDATE " + table + " SET " + col + " = NULL WHERE TRIM(" + col + ") = '';" if not not_null else ""}
                        ALTER TABLE public.{table}
                            ALTER COLUMN {col} TYPE DATE
                            USING NULLIF(LEFT(TRIM({col}), 10), '')::date;
                    END IF;
                END $$;
                """
            )
        )

    # Composite index for RSS curation queries & 30-day retention pruning
    op.execute(
        sa.text(
            """
            CREATE INDEX IF NOT EXISTS idx_rss_feed_pool_status_published
                ON public.rss_feed_pool (status, published_at DESC);
            """
        )
    )

    # Composite index for llm_jobs stuck-job watchdog & 90-day retention pruning
    op.execute(
        sa.text(
            """
            CREATE INDEX IF NOT EXISTS idx_llm_jobs_status_updated
                ON public.llm_jobs (status, updated_at);
            """
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DROP INDEX IF EXISTS public.idx_llm_jobs_status_updated;"))
    op.execute(sa.text("DROP INDEX IF EXISTS public.idx_rss_feed_pool_status_published;"))

    for table, col, _ in reversed(_DATE_MIGRATIONS):
        op.execute(
            sa.text(
                f"""
                DO $$
                DECLARE
                    col_type TEXT;
                BEGIN
                    SELECT data_type INTO col_type
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = '{table}'
                      AND column_name = '{col}';

                    IF col_type = 'date' THEN
                        ALTER TABLE public.{table}
                            ALTER COLUMN {col} TYPE TEXT
                            USING TO_CHAR({col}, 'YYYY-MM-DD');
                    END IF;
                END $$;
                """
            )
        )

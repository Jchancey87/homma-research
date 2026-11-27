"""
backend/services/edge_analytics_service.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Closed-Loop Setup Edge Matrix & Grounded Journal Memory.

Joins `daily_gainers`, `pump_classifications`, `continuation_picks`, and
`screener_alerts` (with 15m forward MFE/MAE from `price_history_1min`) into
a multi-dimensional Setup Edge Matrix sliced by:
  - Float Category × Catalyst Tier
  - RVOL Bucket
  - Time-of-Day (ET)

Also extracts recent `continuation_reflections` lessons and formats a concise,
grounded historical-edge context block for injection into Research / Trade Plan
and AI Tape Coach prompts.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import asyncpg

from services.redis_cache import aget_json, aset_json, get_json, set_json
from validation import EASTERN_TZ

log = logging.getLogger(__name__)

EDGE_MATRIX_CACHE_PREFIX = "analytics:edge_matrix:"
EDGE_MATRIX_TTL = 600  # 10 minutes


# ── Pure bucketizers (unit-testable without DB) ───────────────────────────────

def bucket_float(float_shares: Optional[float]) -> str:
    if float_shares is None or float_shares <= 0:
        return "Unknown"
    if float_shares < 2_000_000:
        return "Micro (<2M)"
    if float_shares < 10_000_000:
        return "Low (2-10M)"
    if float_shares < 50_000_000:
        return "Mid (10-50M)"
    return "Large (50M+)"


def bucket_rvol(rvol: Optional[float]) -> str:
    if rvol is None or rvol <= 0:
        return "Unknown"
    if rvol < 3.0:
        return "Low (<3x)"
    if rvol < 5.0:
        return "Mod (3-5x)"
    if rvol < 10.0:
        return "High (5-10x)"
    return "Extreme (10x+)"


def bucket_time_of_day(hour_et: Optional[int], minute_et: int = 0) -> str:
    if hour_et is None:
        return "Unknown"
    hm = hour_et * 60 + minute_et
    if 4 * 60 <= hm < 9 * 60 + 30:
        return "Pre-Market (4:00-9:30)"
    if 9 * 60 + 30 <= hm < 10 * 60 + 30:
        return "Open Drive (9:30-10:30)"
    if 10 * 60 + 30 <= hm < 12 * 60:
        return "Mid-Morning (10:30-12:00)"
    if 12 * 60 <= hm < 16 * 60:
        return "Afternoon (12:00-16:00)"
    return "After-Hours"


def normalize_catalyst_tier(catalyst_tag: Optional[str], news_fresh: Optional[bool] = None) -> str:
    tag = (catalyst_tag or "").strip().lower()
    if "confirmed" in tag or "tier 1" in tag or "fda" in tag or "earnings" in tag:
        return "Confirmed Catalyst"
    if "no news" in tag or "technical" in tag or "pump" in tag:
        return "Technical / No News"
    if "speculative" in tag or "tier 2" in tag or "tier 3" in tag:
        return "Speculative"
    if news_fresh is True:
        return "Confirmed Catalyst"
    if news_fresh is False:
        return "Technical / No News"
    return "Unclassified"


# ── Pure aggregation engine ───────────────────────────────────────────────────

def _finalize_bucket_stats(records: List[dict]) -> dict:
    n = len(records)
    if n == 0:
        return {
            "samples": 0,
            "win_rate_pct": None,
            "avg_mfe_15m_pct": None,
            "avg_mae_15m_pct": None,
            "d1_continuation_rate_pct": None,
            "avg_gap_pct": None,
        }

    wins = [r["is_win"] for r in records if r.get("is_win") is not None]
    mfes = [r["mfe_15m_pct"] for r in records if r.get("mfe_15m_pct") is not None]
    maes = [r["mae_15m_pct"] for r in records if r.get("mae_15m_pct") is not None]
    conts = [r["d1_continued"] for r in records if r.get("d1_continued") is not None]
    gaps = [r["gap_pct"] for r in records if r.get("gap_pct") is not None]

    return {
        "samples": n,
        "win_rate_pct": round(sum(1 for w in wins if w) / len(wins) * 100.0, 1) if wins else None,
        "avg_mfe_15m_pct": round(sum(mfes) / len(mfes), 2) if mfes else None,
        "avg_mae_15m_pct": round(sum(maes) / len(maes), 2) if maes else None,
        "d1_continuation_rate_pct": round(sum(1 for c in conts if c) / len(conts) * 100.0, 1) if conts else None,
        "avg_gap_pct": round(sum(gaps) / len(gaps), 1) if gaps else None,
    }


def aggregate_edge_matrix(
    joined_rows: List[dict],
    reflections: Optional[List[dict]] = None,
    *,
    days: int = 90,
) -> dict:
    """
    Pure transform turning joined gainer/pump/continuation/alert rows into the
    Setup Edge Matrix across Float×Catalyst, RVOL, and Time-of-Day dimensions.
    """
    float_cat_groups: Dict[tuple[str, str], List[dict]] = defaultdict(list)
    rvol_groups: Dict[str, List[dict]] = defaultdict(list)
    tod_groups: Dict[str, List[dict]] = defaultdict(list)

    for row in joined_rows:
        f_cat = bucket_float(row.get("float_shares"))
        c_tier = normalize_catalyst_tier(
            row.get("catalyst_tag") or row.get("catalyst"),
            row.get("news_fresh"),
        )
        r_bucket = bucket_rvol(row.get("rvol"))
        tod = row.get("time_of_day") or bucket_time_of_day(
            row.get("hour_et"), row.get("minute_et") or 0
        )

        # Normalize outcome booleans
        mfe_15 = row.get("mfe_15m_pct")
        mae_15 = row.get("mae_15m_pct")
        close_loc = row.get("close_location")
        feedback = (row.get("feedback_score") or "").lower()

        is_win: Optional[bool] = None
        if mfe_15 is not None:
            is_win = float(mfe_15) >= 2.0 and (mae_15 is None or float(mae_15) > -3.0)
        elif feedback in ("good", "win", "a", "a+"):
            is_win = True
        elif feedback in ("bad", "loss", "f", "fade"):
            is_win = False
        elif close_loc is not None:
            is_win = float(close_loc) >= 0.55

        d1_continued: Optional[bool] = None
        close_d0 = row.get("close_d0")
        d1_high = row.get("d1_high")
        d1_close = row.get("d1_close")
        if close_d0 and close_d0 > 0:
            if d1_high is not None:
                d1_continued = (float(d1_high) >= float(close_d0) * 1.05) or (
                    d1_close is not None and float(d1_close) > float(close_d0)
                )
            elif d1_close is not None:
                d1_continued = float(d1_close) > float(close_d0)

        norm = {
            "gap_pct": float(row["gap_pct"]) if row.get("gap_pct") is not None else None,
            "mfe_15m_pct": float(mfe_15) if mfe_15 is not None else None,
            "mae_15m_pct": float(mae_15) if mae_15 is not None else None,
            "is_win": is_win,
            "d1_continued": d1_continued,
        }

        float_cat_groups[(f_cat, c_tier)].append(norm)
        rvol_groups[r_bucket].append(norm)
        if tod != "Unknown":
            tod_groups[tod].append(norm)

    by_float_catalyst = [
        {
            "float_category": f_cat,
            "catalyst_tier": c_tier,
            **_finalize_bucket_stats(recs),
        }
        for (f_cat, c_tier), recs in sorted(
            float_cat_groups.items(), key=lambda kv: -len(kv[1])
        )
    ]

    rvol_order = ["Extreme (10x+)", "High (5-10x)", "Mod (3-5x)", "Low (<3x)", "Unknown"]
    by_rvol = [
        {"rvol_bucket": b, **_finalize_bucket_stats(rvol_groups[b])}
        for b in rvol_order
        if b in rvol_groups
    ]

    tod_order = [
        "Pre-Market (4:00-9:30)",
        "Open Drive (9:30-10:30)",
        "Mid-Morning (10:30-12:00)",
        "Afternoon (12:00-16:00)",
        "After-Hours",
    ]
    by_time_of_day = [
        {"time_of_day": t, **_finalize_bucket_stats(tod_groups[t])}
        for t in tod_order
        if t in tod_groups
    ]

    top_edges = sorted(
        [
            c for c in by_float_catalyst
            if c["samples"] >= 3 and c["win_rate_pct"] is not None
        ],
        key=lambda c: (c["win_rate_pct"] or 0.0, c["samples"]),
        reverse=True,
    )[:5]

    return {
        "days": days,
        "total_samples": len(joined_rows),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "by_float_catalyst": by_float_catalyst,
        "by_rvol": by_rvol,
        "by_time_of_day": by_time_of_day,
        "top_edges": top_edges,
        "recent_reflections": reflections or [],
    }


def format_grounded_journal_memory(
    matrix: dict,
    *,
    float_shares: Optional[float] = None,
    catalyst_tag: Optional[str] = None,
    news_fresh: Optional[bool] = None,
    rvol: Optional[float] = None,
    hour_et: Optional[int] = None,
    minute_et: int = 0,
    sector: Optional[str] = None,
) -> str:
    """
    Build a concise, grounded prompt block citing matching historical edge stats
    and recent continuation reflections so AI verdicts stay calibrated to this
    trader's actual journal outcomes.
    """
    lines: List[str] = []
    f_cat = bucket_float(float_shares)
    c_tier = normalize_catalyst_tier(catalyst_tag, news_fresh)
    r_bucket = bucket_rvol(rvol)
    tod = bucket_time_of_day(hour_et, minute_et) if hour_et is not None else None

    # 1. Match Float x Catalyst cell
    fc_match = next(
        (
            row for row in matrix.get("by_float_catalyst", [])
            if row["float_category"] == f_cat and row["catalyst_tier"] == c_tier
        ),
        None,
    )
    if fc_match and fc_match.get("samples", 0) > 0:
        wr = f"{fc_match['win_rate_pct']}%" if fc_match.get("win_rate_pct") is not None else "N/A"
        mfe = f"+{fc_match['avg_mfe_15m_pct']}%" if fc_match.get("avg_mfe_15m_pct") is not None else "N/A"
        mae = f"{fc_match['avg_mae_15m_pct']}%" if fc_match.get("avg_mae_15m_pct") is not None else "N/A"
        d1 = f"{fc_match['d1_continuation_rate_pct']}%" if fc_match.get("d1_continuation_rate_pct") is not None else "N/A"
        lines.append(
            f"- Matching Setup Bucket ({f_cat} × {c_tier}, n={fc_match['samples']}): "
            f"Win Rate {wr} | Avg 15m MFE {mfe} / MAE {mae} | D+1 Continuation {d1}"
        )

    # 2. Match RVOL bucket
    rvol_match = next(
        (row for row in matrix.get("by_rvol", []) if row["rvol_bucket"] == r_bucket),
        None,
    )
    if rvol_match and rvol_match.get("samples", 0) > 0:
        wr = f"{rvol_match['win_rate_pct']}%" if rvol_match.get("win_rate_pct") is not None else "N/A"
        lines.append(
            f"- RVOL Bucket ({r_bucket}, n={rvol_match['samples']}): "
            f"Win Rate {wr} | Avg Gap +{rvol_match.get('avg_gap_pct') or 0:.1f}%"
        )

    # 3. Match Time-of-Day bucket
    if tod:
        tod_match = next(
            (row for row in matrix.get("by_time_of_day", []) if row["time_of_day"] == tod),
            None,
        )
        if tod_match and tod_match.get("samples", 0) > 0:
            wr = f"{tod_match['win_rate_pct']}%" if tod_match.get("win_rate_pct") is not None else "N/A"
            mfe = f"+{tod_match['avg_mfe_15m_pct']}%" if tod_match.get("avg_mfe_15m_pct") is not None else "N/A"
            lines.append(
                f"- Time-of-Day Window ({tod}, n={tod_match['samples']}): "
                f"Win Rate {wr} | Avg 15m MFE {mfe}"
            )

    # 4. Top historical edge summary if no direct bucket matched
    if not lines and matrix.get("top_edges"):
        best = matrix["top_edges"][0]
        lines.append(
            f"- Trader's Strongest Historical Edge: {best['float_category']} × {best['catalyst_tier']} "
            f"(Win Rate {best['win_rate_pct']}%, n={best['samples']})"
        )

    # 5. Recent continuation_reflections lessons & sector/float warnings
    reflections = matrix.get("recent_reflections", [])[:3]
    for r in reflections:
        lessons = r.get("lessons_json") or {}
        avoid_sectors = lessons.get("avoid_sectors") or []
        max_float = lessons.get("max_float")
        warning_bits = []
        if avoid_sectors:
            warning_bits.append(f"Avoid sectors: {', '.join(avoid_sectors)}")
            if sector and any(s.lower() == sector.lower() for s in avoid_sectors):
                warning_bits.append(f"WARNING: {sector} is on your avoid list!")
        if max_float:
            warning_bits.append(f"Max float rule: {float(max_float) / 1e6:.1f}M")
            if float_shares and float_shares > float(max_float):
                warning_bits.append("WARNING: Float exceeds personal max_float guardrail!")
        snippet = (r.get("reflection_text") or "").strip().replace("\n", " ")[:180]
        header = f"- Reflection ({r.get('date')}): "
        details = "; ".join(warning_bits) if warning_bits else snippet
        if details:
            lines.append(header + details)

    if not lines:
        return "No matching historical journal edge stats recorded yet."
    return "\n".join(lines)


# ── DB Query Layer (AsyncPG + Sync Pool) ──────────────────────────────────────

_EDGE_QUERY_SQL = """
WITH alert_15m AS (
    SELECT
        a.symbol,
        (a.alert_time AT TIME ZONE 'America/New_York')::date AS alert_date,
        EXTRACT(HOUR FROM (a.alert_time AT TIME ZONE 'America/New_York'))::int AS hour_et,
        EXTRACT(MINUTE FROM (a.alert_time AT TIME ZONE 'America/New_York'))::int AS minute_et,
        a.trigger_price,
        a.rel_vol,
        a.gap_pct,
        a.float_shares,
        a.catalyst,
        a.feedback_score,
        (
            SELECT MAX((ph.high - a.trigger_price) / NULLIF(a.trigger_price, 0) * 100.0)
            FROM price_history_1min ph
            WHERE ph.symbol = a.symbol
              AND ph.timestamp > a.alert_time
              AND ph.timestamp <= a.alert_time + INTERVAL '15 minutes'
        ) AS mfe_15m_pct,
        (
            SELECT MIN((ph.low - a.trigger_price) / NULLIF(a.trigger_price, 0) * 100.0)
            FROM price_history_1min ph
            WHERE ph.symbol = a.symbol
              AND ph.timestamp > a.alert_time
              AND ph.timestamp <= a.alert_time + INTERVAL '15 minutes'
        ) AS mae_15m_pct
    FROM screener_alerts a
    WHERE a.alert_time >= NOW() - ($1::int * INTERVAL '1 day')
      AND a.trigger_price > 0
    ORDER BY a.alert_time DESC
    LIMIT 1500
)
SELECT
    g.ticker,
    g.date,
    g.gap_pct,
    COALESCE(g.float_shares, pc.float_shares, al.float_shares) AS float_shares,
    COALESCE(g.rvol_15m, pc.rvol, al.rel_vol) AS rvol,
    COALESCE(pc.catalyst_tag, g.catalyst, al.catalyst) AS catalyst_tag,
    g.news_fresh,
    g.close_location,
    cp.close_d0,
    cp.d1_high,
    cp.d1_close,
    al.hour_et,
    al.minute_et,
    al.mfe_15m_pct,
    al.mae_15m_pct,
    al.feedback_score
FROM daily_gainers g
LEFT JOIN pump_classifications pc
  ON pc.ticker = g.ticker AND pc.date = g.date
LEFT JOIN continuation_picks cp
  ON cp.ticker = g.ticker AND cp.date = g.date
LEFT JOIN LATERAL (
    SELECT * FROM alert_15m a
    WHERE a.symbol = g.ticker AND a.alert_date = g.date
    LIMIT 1
) al ON TRUE
WHERE g.date >= (CURRENT_DATE - ($1::int * INTERVAL '1 day'))::date
ORDER BY g.date DESC
LIMIT 2000
"""

_REFLECTIONS_SQL = """
SELECT date::text AS date, reflection_text, lessons_json
FROM continuation_reflections
ORDER BY date DESC
LIMIT 5
"""


async def compute_setup_edge_matrix(
    db: asyncpg.Connection,
    days: int = 90,
    *,
    force_refresh: bool = False,
) -> dict:
    """Compute (and Redis-cache) the closed-loop Setup Edge Matrix."""
    days = max(7, min(365, int(days)))
    cache_key = f"{EDGE_MATRIX_CACHE_PREFIX}{days}"
    if not force_refresh:
        cached = await aget_json(cache_key)
        if isinstance(cached, dict):
            return cached

    rows = []
    reflections = []
    try:
        db_rows = await db.fetch(_EDGE_QUERY_SQL, days)
        rows = [dict(r) for r in db_rows]
    except Exception as exc:
        log.warning("[edge_analytics] Edge matrix query failed (falling back to gainers-only): %s", exc)
        try:
            fallback_rows = await db.fetch(
                """SELECT g.ticker, g.date, g.gap_pct, g.float_shares, g.rvol_15m AS rvol,
                          g.news_fresh, g.close_location, cp.close_d0, cp.d1_high, cp.d1_close
                   FROM daily_gainers g
                   LEFT JOIN continuation_picks cp ON cp.ticker = g.ticker AND cp.date = g.date
                   WHERE g.date >= (CURRENT_DATE - ($1::int * INTERVAL '1 day'))::date
                   ORDER BY g.date DESC LIMIT 2000""",
                days,
            )
            rows = [dict(r) for r in fallback_rows]
        except Exception as exc2:
            log.warning("[edge_analytics] Fallback query failed: %s", exc2)

    try:
        ref_rows = await db.fetch(_REFLECTIONS_SQL)
        reflections = [dict(r) for r in ref_rows]
    except Exception as exc:
        log.debug("[edge_analytics] Reflections fetch skipped: %s", exc)

    matrix = aggregate_edge_matrix(rows, reflections, days=days)
    await aset_json(cache_key, matrix, EDGE_MATRIX_TTL)
    return matrix


def get_cached_edge_matrix_sync(days: int = 90) -> Optional[dict]:
    """
    Fast synchronous lookup for Tape Coach & Research prompt grounding.
    Checks Redis cache first; if cold, queries via pooled psycopg2 connection.
    """
    cache_key = f"{EDGE_MATRIX_CACHE_PREFIX}{days}"
    cached = get_json(cache_key)
    if isinstance(cached, dict):
        return cached

    try:
        from database import get_connection

        sql_pg = _EDGE_QUERY_SQL.replace("$1::int", "%s")
        with get_connection() as conn:
            cur = conn.execute(sql_pg, (days, days))
            rows = [dict(r) for r in cur.fetchall()]
            ref_cur = conn.execute(_REFLECTIONS_SQL)
            reflections = [dict(r) for r in ref_cur.fetchall()]
        matrix = aggregate_edge_matrix(rows, reflections, days=days)
        set_json(cache_key, matrix, EDGE_MATRIX_TTL)
        return matrix
    except Exception as exc:
        log.debug("[edge_analytics] Sync edge matrix lookup skipped: %s", exc)
        return None


def build_grounded_journal_memory_sync(
    *,
    float_shares: Optional[float] = None,
    catalyst_tag: Optional[str] = None,
    news_fresh: Optional[bool] = None,
    rvol: Optional[float] = None,
    sector: Optional[str] = None,
    days: int = 90,
) -> str:
    """Return formatted historical journal edge memory for prompt injection (non-fatal)."""
    matrix = get_cached_edge_matrix_sync(days=days)
    if not matrix:
        return "No historical journal edge stats available yet."
    now_et = datetime.now(EASTERN_TZ)
    return format_grounded_journal_memory(
        matrix,
        float_shares=float_shares,
        catalyst_tag=catalyst_tag,
        news_fresh=news_fresh,
        rvol=rvol,
        hour_et=now_et.hour,
        minute_et=now_et.minute,
        sector=sector,
    )

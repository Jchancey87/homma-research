"""
services/continuation_analytics.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Deep module that owns the continuation-picks performance scorecard.

Public surface:

    async def compute_performance_stats(db) -> dict

Router forwards to this. All pure transforms are split into helpers that
can be unit-tested without a DB.

Originally extracted from routers/continuation.py:144-282 (RFC-001).
"""
from __future__ import annotations

import logging
import math
from typing import Optional

import asyncpg

log = logging.getLogger(__name__)

# Win / super-win thresholds (percent above Day-0 close)
WIN_THRESHOLD_PCT = 10.0
SUPER_WIN_THRESHOLD_PCT = 30.0

# Float tier boundaries (shares)
_FLOAT_TIERS = (
    (5_000_000,        "< 5M"),
    (10_000_000,       "5M - 10M"),
    (50_000_000,       "10M - 50M"),
)
_GAP_TIERS = (
    (20.0, "< 20%"),
    (40.0, "20% - 40%"),
)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def compute_performance_stats(db: asyncpg.Connection) -> dict:
    """
    Compute a statistical scorecard of continuation picks performance.

    Returns:
        {"summary": {...}, "groups": {float_category, gap_category, sector,
                                       dilution_risk, news_freshness}}
    """
    rows = await db.fetch(
        """SELECT ticker, date, gap_pct, float_shares, sector, rank, close_d0,
                  d1_open, d1_high, d1_low, d1_close, d1_volume,
                  d2_open, d2_high, d2_low, d2_close, d2_volume,
                  d3_open, d3_high, d3_low, d3_close, d3_volume,
                  market_cap, shares_outstanding, cash, runway_months, dilution_risk, news_fresh
           FROM continuation_picks
           WHERE close_d0 IS NOT NULL"""
    )
    picks = rows_to_dicts(rows)
    if not picks:
        return {"summary": {}, "groups": {}}

    completed = [p for p in (_enrich_pick(p) for p in picks) if p is not None]
    if not completed:
        return {"summary": {}, "groups": {}}

    return {
        "summary": _compute_summary(completed),
        "groups": {
            "float_category":  _compute_group_stats(completed, "float_cat"),
            "gap_category":    _compute_group_stats(completed, "gap_cat"),
            "sector":          _compute_group_stats(completed, "sector"),
            "dilution_risk":   _compute_group_stats(completed, "dilution_risk"),
            "news_freshness":  _compute_group_stats(completed, "news_fresh"),
        },
    }


# ─── asyncpg Record → plain dict shim ────────────────────────────────────────

def rows_to_dicts(rows) -> list[dict]:
    """Convert asyncpg Record list to a list of plain dicts."""
    return [dict(r) for r in rows]


# ─── Pick enrichment (pure) ──────────────────────────────────────────────────

def _clean_val(v) -> Optional[float]:
    if v is None:
        return None
    try:
        fv = float(v)
        return None if math.isnan(fv) or math.isinf(fv) else fv
    except (ValueError, TypeError):
        return None


def _enrich_pick(p: dict) -> Optional[dict]:
    """
    Compute max-extension, day-returns, win flags, and category labels for a
    single continuation pick. Returns None for picks missing a valid close_d0.
    """
    c0 = _clean_val(p.get("close_d0"))
    if not c0 or c0 <= 0:
        return None

    d1_h, d2_h, d3_h = _clean_val(p.get("d1_high")), _clean_val(p.get("d2_high")), _clean_val(p.get("d3_high"))
    d1_c, d2_c, d3_c = _clean_val(p.get("d1_close")), _clean_val(p.get("d2_close")), _clean_val(p.get("d3_close"))

    highs = [h for h in (d1_h, d2_h, d3_h) if h is not None]
    max_high = max(highs) if highs else c0
    max_ext = ((max_high - c0) / c0) * 100.0

    d1_ret = ((d1_c - c0) / c0) * 100.0 if d1_c is not None else 0.0
    d2_ret = ((d2_c - c0) / c0) * 100.0 if d2_c is not None else 0.0
    d3_ret = ((d3_c - c0) / c0) * 100.0 if d3_c is not None else 0.0

    return {
        "ticker":         p["ticker"],
        "max_ext":        max_ext,
        "d1_ret":         d1_ret,
        "d2_ret":         d2_ret,
        "d3_ret":         d3_ret,
        "is_win":         max_ext >= WIN_THRESHOLD_PCT,
        "is_super_win":   max_ext >= SUPER_WIN_THRESHOLD_PCT,
        "float_cat":      _categorize_float(p.get("float_shares")),
        "gap_cat":        _categorize_gap(p.get("gap_pct")),
        "sector":         p.get("sector") or "Unknown",
        "dilution_risk":  p.get("dilution_risk") or "Unknown",
        "news_fresh":     p.get("news_fresh"),
    }


def _categorize_float(f) -> str:
    if f is None:
        return "Unknown"
    for boundary, label in _FLOAT_TIERS:
        if f < boundary:
            return label
    return "> 50M"


def _categorize_gap(g) -> str:
    if g is None:
        return "Unknown"
    for boundary, label in _GAP_TIERS:
        if g < boundary:
            return label
    return "> 40%"


# ─── Summary (pure) ──────────────────────────────────────────────────────────

def _compute_summary(completed: list[dict]) -> dict:
    total = len(completed)
    if total == 0:
        return {
            "total_picks": 0,
            "win_rate": 0.0,
            "super_win_rate": 0.0,
            "avg_max_ext": 0.0,
            "avg_d1_ret": 0.0,
            "avg_d3_ret": 0.0,
        }
    wins = sum(1 for p in completed if p["is_win"])
    super_wins = sum(1 for p in completed if p["is_super_win"])

    def _clean_avg(vals: list[float]) -> float:
        clean = [v for v in vals if v is not None and not math.isnan(v) and not math.isinf(v)]
        return round(sum(clean) / len(clean), 1) if clean else 0.0

    avg_max_ext = _clean_avg([p["max_ext"] for p in completed])
    avg_d1_ret = _clean_avg([p["d1_ret"] for p in completed])
    avg_d3_ret = _clean_avg([p["d3_ret"] for p in completed])

    return {
        "total_picks":     total,
        "win_rate":        round((wins / total) * 100.0, 1),
        "super_win_rate":  round((super_wins / total) * 100.0, 1),
        "avg_max_ext":     avg_max_ext,
        "avg_d1_ret":      avg_d1_ret,
        "avg_d3_ret":      avg_d3_ret,
    }


# ─── Group stats (pure) ──────────────────────────────────────────────────────

def _compute_group_stats(completed: list[dict], group_key: str) -> list[dict]:
    """Group by `group_key` and compute win-rate, super-win-rate, avg max-ext."""
    grouped: dict = {}
    for p in completed:
        val = p[group_key]
        grouped.setdefault(val, []).append(p)

    stats: list[dict] = []
    for name, items in grouped.items():
        g_total = len(items)
        g_wins = sum(1 for x in items if x["is_win"])
        g_super = sum(1 for x in items if x["is_super_win"])
        clean_ext = [x["max_ext"] for x in items if x.get("max_ext") is not None and not math.isnan(x["max_ext"]) and not math.isinf(x["max_ext"])]
        g_avg_ext = round(sum(clean_ext) / len(clean_ext), 1) if clean_ext else 0.0
        stats.append({
            "group_value":     str(name),
            "count":           g_total,
            "win_rate":        round((g_wins / g_total) * 100.0, 1),
            "super_win_rate":  round((g_super / g_total) * 100.0, 1),
            "avg_max_ext":     g_avg_ext,
        })
    stats.sort(key=lambda x: x["count"], reverse=True)
    return stats

"""
Tier 3 verification tests:
- Closed-Loop Setup Edge Matrix aggregation (Float x Catalyst, RVOL, Time-of-Day, D+1 continuation, 15m MFE/MAE)
- Grounded Journal Memory formatting & injection into Trade Plan and Tape Coach prompts
- Automated Pre-Market PIPE & SEC Dilution Scanner (S-3, 424B5 ATM, toxic warrants, PIPE 8-K) + Celery Beat registration
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

from services.edge_analytics_service import (
    aggregate_edge_matrix,
    bucket_float,
    bucket_rvol,
    bucket_time_of_day,
    format_grounded_journal_memory,
    normalize_catalyst_tier,
)
from services.dilution_scanner_service import (
    classify_dilution_badge,
    scan_top_gappers_dilution,
)
from services.trade_plan_service import _build_trade_plan_prompt
from services.tape_reader_service import generate_ai_coach_callout


def test_edge_analytics_bucketizers_and_aggregation():
    assert bucket_float(1_200_000) == "Micro (<2M)"
    assert bucket_float(5_000_000) == "Low (2-10M)"
    assert bucket_float(25_000_000) == "Mid (10-50M)"
    assert bucket_float(80_000_000) == "Large (50M+)"

    assert bucket_rvol(2.0) == "Low (<3x)"
    assert bucket_rvol(4.2) == "Mod (3-5x)"
    assert bucket_rvol(7.5) == "High (5-10x)"
    assert bucket_rvol(14.0) == "Extreme (10x+)"

    assert bucket_time_of_day(7, 45) == "Pre-Market (4:00-9:30)"
    assert bucket_time_of_day(9, 45) == "Open Drive (9:30-10:30)"
    assert bucket_time_of_day(11, 15) == "Mid-Morning (10:30-12:00)"
    assert bucket_time_of_day(14, 0) == "Afternoon (12:00-16:00)"

    assert normalize_catalyst_tier("Confirmed Catalyst") == "Confirmed Catalyst"
    assert normalize_catalyst_tier("Technical / No News") == "Technical / No News"
    assert normalize_catalyst_tier(None, news_fresh=True) == "Confirmed Catalyst"

    rows = [
        {
            "ticker": "AAA",
            "gap_pct": 45.0,
            "float_shares": 4_000_000,
            "rvol": 12.0,
            "catalyst_tag": "Confirmed Catalyst",
            "hour_et": 9,
            "minute_et": 40,
            "mfe_15m_pct": 6.5,
            "mae_15m_pct": -1.2,
            "close_d0": 5.0,
            "d1_high": 5.8,
            "d1_close": 5.4,
        },
        {
            "ticker": "BBB",
            "gap_pct": 30.0,
            "float_shares": 6_000_000,
            "rvol": 11.0,
            "catalyst_tag": "Confirmed Catalyst",
            "hour_et": 9,
            "minute_et": 50,
            "mfe_15m_pct": 4.0,
            "mae_15m_pct": -0.8,
            "close_d0": 4.0,
            "d1_high": 4.5,
            "d1_close": 4.1,
        },
        {
            "ticker": "CCC",
            "gap_pct": 22.0,
            "float_shares": 3_500_000,
            "rvol": 10.5,
            "catalyst_tag": "Confirmed Catalyst",
            "hour_et": 10,
            "minute_et": 10,
            "mfe_15m_pct": 0.5,
            "mae_15m_pct": -4.2,
            "close_d0": 3.0,
            "d1_high": 3.05,
            "d1_close": 2.7,
        },
        {
            "ticker": "DDD",
            "gap_pct": 18.0,
            "float_shares": 30_000_000,
            "rvol": 2.5,
            "catalyst_tag": "Technical / No News",
            "hour_et": 14,
            "minute_et": 15,
            "mfe_15m_pct": 0.8,
            "mae_15m_pct": -3.5,
        },
    ]

    reflections = [
        {
            "date": "2026-11-25",
            "reflection_text": "Avoid chasing no-news biotech pumps in afternoon.",
            "lessons_json": {"avoid_sectors": ["Biotech"], "max_float": 10_000_000},
        }
    ]
    matrix = aggregate_edge_matrix(rows, reflections, days=90)

    assert matrix["total_samples"] == 4
    low_cat = next(
        r for r in matrix["by_float_catalyst"]
        if r["float_category"] == "Low (2-10M)" and r["catalyst_tier"] == "Confirmed Catalyst"
    )
    assert low_cat["samples"] == 3
    assert low_cat["win_rate_pct"] == 66.7
    assert low_cat["d1_continuation_rate_pct"] == 66.7
    assert low_cat["avg_mfe_15m_pct"] == 3.67
    assert len(matrix["top_edges"]) == 1

    memory = format_grounded_journal_memory(
        matrix,
        float_shares=15_000_000,
        catalyst_tag="Confirmed Catalyst",
        rvol=11.0,
        hour_et=9,
        minute_et=45,
        sector="Biotech",
    )
    assert "Extreme (10x+)" in memory
    assert "Open Drive (9:30-10:30)" in memory
    assert "WARNING: Biotech is on your avoid list!" in memory
    assert "WARNING: Float exceeds personal max_float guardrail!" in memory


def test_trade_plan_and_tape_coach_prompts_inject_grounded_memory():
    bundle = {
        "risk": {},
        "catalyst": {},
        "context": {},
        "pipe": {},
        "journal_edge_memory": "- Matching Setup Bucket (Low (2-10M) × Confirmed Catalyst, n=12): Win Rate 75.0%",
    }
    tp_prompt = _build_trade_plan_prompt("SMX", "2026-11-27", bundle, has_chart=False)
    assert "Win Rate 75.0%" in tp_prompt
    assert "Historical Journal Edge" in tp_prompt

    mock_transport = MagicMock()
    mock_transport.chat.return_value = '{"callout": "Tight coil.", "actionable_play": "Break over HOD."}'
    metrics = {
        "last_price": 4.20,
        "ema9": 4.12,
        "dist_to_ema9_pct": 1.9,
        "pullback_count": 2,
        "vol_dryup_pct": 55.0,
        "psych_wall": 4.50,
        "dist_to_psych_cents": 30,
        "vwap": 4.05,
        "active_patterns": ["BULL_FLAG"],
        "tape_velocity": "contracting",
    }
    with patch(
        "services.edge_analytics_service.build_grounded_journal_memory_sync",
        return_value="- Reflection (2026-11-25): Avoid Biotech",
    ):
        res = generate_ai_coach_callout("SMX", metrics, "BULL_FLAG_COILING", "HIGH", transport=mock_transport)

    assert res["callout"] == "Tight coil."
    sent_prompt = mock_transport.chat.call_args.kwargs["prompt"]
    assert "Avoid Biotech" in sent_prompt


def test_dilution_scanner_classifies_s3_424b5_and_toxic_pipe():
    badge = classify_dilution_badge(
        "abcd",
        pipe_res={"is_pipe": True, "deal_score": 1, "toxic_signals": ["death spiral", "floor price"], "filing_date": "2026-11-20"},
        sec_filings=[{"form": "S-3", "filed": "2026-11-10"}, {"form": "424B5", "filed": "2026-11-22"}],
        toxic_hits=[{"form": "8-K"}],
    )
    assert badge["ticker"] == "ABCD"
    assert badge["has_dilution_risk"] is True
    assert badge["severity"] == "HIGH"
    assert badge["is_pipe"] is True
    assert any("424B5" in f for f in badge["flags"])
    assert any("S-3" in f for f in badge["flags"])

    clean = classify_dilution_badge("CLEAN", pipe_res={"is_pipe": False}, sec_filings=[], toxic_hits=[])
    assert clean["has_dilution_risk"] is False
    assert clean["severity"] == "NONE"


def test_scan_top_gappers_dilution_and_celery_schedule():
    from fastapi_app.celery_app import celery_app
    from services import redis_cache

    assert "premarket-pipe-dilution-scan" in celery_app.conf.beat_schedule
    assert celery_app.conf.beat_schedule["premarket-pipe-dilution-scan"]["task"] == "tasks.premarket_pipe_dilution_scan"

    redis_cache.clear_fallback_cache("dilution:badge:")
    with patch.object(redis_cache, "_get_sync_redis", return_value=None), \
         patch("services.pipe_service.detect_pipe_filing", return_value={"is_pipe": True, "deal_score": 2, "toxic_signals": ["floor price"]}), \
         patch("services.risk_service._get_sec_dilution_filings", return_value=[{"form": "424B5", "filed": "2026-11-25"}]), \
         patch("services.risk_service._get_sec_toxic_search", return_value=[]):
        out = scan_top_gappers_dilution(tickers=["DILU", "TEST"], limit=20, anchor_date="2026-11-27", force=True)

    assert out["scanned"] == 2
    assert out["flagged"] == 2
    assert out["badges"]["DILU"]["severity"] == "HIGH"
    assert out["badges"]["DILU"]["is_pipe"] is True

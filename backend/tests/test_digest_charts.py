"""
backend/tests/test_digest_charts.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit tests for digest_chart_service and continuation top 5 key levels calculation,
chart generation, and parsing logic.
"""
import os
import pytest
import pandas as pd
import numpy as np
from unittest.mock import patch, MagicMock

from services.digest_chart_service import (
    calculate_key_levels,
    generate_continuation_chart,
    format_watchlist_text_summary,
)
from jobs.daily_analysis_report import parse_and_save_top_picks, _build_gainers_table_md


def _create_mock_candle_df():
    """Create synthetic 5-minute candle DataFrame with 50 bars."""
    dates = pd.date_range("2026-08-26 09:30", periods=50, freq="5min", tz="America/New_York")
    opens = np.linspace(5.0, 7.5, 50)
    highs = opens + np.random.uniform(0.1, 0.5, 50)
    lows = opens - np.random.uniform(0.1, 0.3, 50)
    closes = opens + np.random.uniform(-0.1, 0.4, 50)
    volumes = np.random.randint(10000, 50000, 50)

    df = pd.DataFrame(
        {
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": volumes,
        },
        index=dates,
    )
    return df


def test_calculate_key_levels_with_df():
    df = _create_mock_candle_df()
    ticker = "TEST"
    date_str = "2026-08-26"
    gainer_data = {
        "ticker": "TEST",
        "close_price": 7.50,
        "prev_close": 5.00,
        "float_shares": 3000000.0,
        "rvol_15m": 12.5,
    }

    levels = calculate_key_levels(ticker, date_str, df=df, gainer_data=gainer_data)

    assert levels["ticker"] == "TEST"
    assert levels["date"] == "2026-08-26"
    assert levels["hod"] > 0
    assert levels["lod"] > 0
    assert levels["vwap"] > 0
    assert levels["support_1"] > 0
    assert levels["resistance_1"] >= levels["hod"]
    assert levels["stop_loss"] > 0
    assert levels["breakout_trigger"] >= levels["resistance_1"]
    assert len(levels["alert_triggers"]) == 4

    # Verify trigger labels
    labels = [t["label"] for t in levels["alert_triggers"]]
    assert any("Breakout" in l for l in labels)
    assert any("VWAP" in l for l in labels)
    assert any("Support" in l for l in labels)
    assert any("Invalidation" in l for l in labels)


def test_generate_continuation_chart(tmp_path):
    df = _create_mock_candle_df()
    ticker = "MOMT"
    date_str = "2026-08-26"
    storage_dir = str(tmp_path / "charts")

    result = generate_continuation_chart(
        ticker=ticker,
        date_str=date_str,
        df=df,
        storage_dir=storage_dir,
    )

    assert result["ticker"] == "MOMT"
    assert result["date"] == "2026-08-26"
    assert os.path.exists(result["filepath"])
    assert os.path.getsize(result["filepath"]) > 1000  # valid image file


def test_format_watchlist_text_summary():
    picks = [
        {
            "ticker": "CRE",
            "reason": "Top gap runner with fresh catalyst",
            "rating": "🟢 HIGH",
            "close_price": 6.81,
            "key_levels": {
                "close_price": 6.81,
                "hod": 8.60,
                "vwap": 6.85,
                "support_1": 5.67,
                "stop_loss": 5.40,
                "atr_14": 0.45,
                "alert_triggers": [
                    {
                        "label": "🚀 Breakout Alert (HOD / Resistance)",
                        "price": 8.60,
                        "action": "Alert on break of $8.60",
                    },
                    {
                        "label": "⚖️ VWAP Support / Reclaim Alert",
                        "price": 6.85,
                        "action": "Alert on VWAP bounce",
                    },
                ],
            },
        }
    ]

    summary = format_watchlist_text_summary(picks)
    assert "Top 5 Continuation Watchlist" in summary
    assert "CRE" in summary
    assert "$8.60" in summary
    assert "$6.85" in summary
    assert "Breakout Alert" in summary


def test_build_gainers_table_md():
    gainers = [
        {
            "ticker": "RUNR",
            "close_price": 4.50,
            "extended_change_pct": 85.5,
            "gap_pct": 60.0,
            "float_shares": 2500000.0,
            "rvol_15m": 22.4,
            "sector": "Healthcare",
            "news_headline": "FDA approval granted for Phase 3 study",
        }
    ]
    md = _build_gainers_table_md(gainers)
    assert "RUNR" in md
    assert "+85.5%" in md
    assert "2.5M" in md
    assert "22.4x" in md
    assert "FDA approval" in md


@patch("jobs.daily_analysis_report.get_connection")
def test_parse_and_save_top_picks(mock_get_conn):
    mock_conn = MagicMock()
    mock_get_conn.return_value.__enter__.return_value = mock_conn

    continuation_md = """
# Daily Report

## 🏆 Top Picks for Continuation Watch
1. TSTA - Strong low float momentum and fresh contract win.
2. TSTB - Clean consolidation over VWAP with high relative volume.
3. TSTC - Biotech runner breaking multi-month highs.

## ⚠️ Avoid List
- AVD1 - Heavy dilution risk.
"""
    gainers = [
        {"ticker": "TSTA", "gap_pct": 50.0, "float_shares": 2000000.0, "rvol_15m": 15.0, "sector": "Tech"},
        {"ticker": "TSTB", "gap_pct": 30.0, "float_shares": 4000000.0, "rvol_15m": 8.0, "sector": "Energy"},
        {"ticker": "TSTC", "gap_pct": 25.0, "float_shares": 3500000.0, "rvol_15m": 6.0, "sector": "Healthcare"},
        {"ticker": "TSTD", "gap_pct": 20.0, "float_shares": 1500000.0, "rvol_15m": 5.0, "sector": "Industrials"},
        {"ticker": "TSTE", "gap_pct": 18.0, "float_shares": 8000000.0, "rvol_15m": 4.0, "sector": "Tech"},
    ]

    picks = parse_and_save_top_picks(continuation_md, "2026-08-26", gainers)

    # Should have 5 picks (3 from markdown + 2 fallback to fill top 5)
    assert len(picks) == 5
    tickers = [p["ticker"] for p in picks]
    assert "TSTA" in tickers
    assert "TSTB" in tickers
    assert "TSTC" in tickers
    assert "TSTD" in tickers
    assert "TSTE" in tickers

    # Verify database calls were made for all 5 picks
    assert mock_conn.execute.call_count == 5

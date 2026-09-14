import pytest
from unittest.mock import MagicMock
from backend.services.tape_reader_service import (
    calculate_psych_wall,
    extract_tape_metrics,
    classify_setup_state,
    build_fallback_coach_commentary,
    get_tape_coach_analysis,
    clear_tape_cache,
)

def test_calculate_psych_wall():
    # Price $3.42 -> next half dollar is $3.50, distance 8 cents
    wall, cents, pct = calculate_psych_wall(3.42)
    assert wall == 3.50
    assert cents == 8
    assert pct > 0

    # Price $3.50 -> next wall is $4.00
    wall, cents, pct = calculate_psych_wall(3.50)
    assert wall == 4.00
    assert cents == 50

    # Price $4.85 -> next wall is $5.00, distance 15 cents
    wall, cents, pct = calculate_psych_wall(4.85)
    assert wall == 5.00
    assert cents == 15


def test_extract_tape_metrics_empty():
    res = extract_tape_metrics([], current_price=5.25)
    assert res["last_price"] == 5.25
    assert res["psych_wall"] == 5.50
    assert res["pullback_count"] == 0
    assert res["dist_to_ema9_pct"] == 0.0


def test_extract_tape_metrics_and_classification():
    # Generate 15 candles: big green pole then 3 red consolidation candles with declining volume
    candles = []
    base_price = 4.00
    # 10 green impulse candles
    for i in range(10):
        c_open = base_price + (i * 0.08)
        c_close = c_open + 0.06
        candles.append({"o": c_open, "h": c_close + 0.02, "l": c_open - 0.01, "c": c_close, "v": 10000 + (i * 2000)})

    peak_price = candles[-1]["c"]
    # 3 red candles with drying volume
    for i in range(3):
        c_open = peak_price - (i * 0.02)
        c_close = c_open - 0.03
        candles.append({"o": c_open, "h": c_open + 0.01, "l": c_close - 0.01, "c": c_close, "v": 4000 - (i * 1000)})

    metrics = extract_tape_metrics(candles)
    assert metrics["pullback_count"] == 3
    assert metrics["vol_dryup_pct"] > 0
    assert metrics["ema9"] > 0

    label, urgency = classify_setup_state(metrics)
    assert label in ("BULL_FLAG_COILING", "MICRO_PULLBACK_HOLD", "PSYCH_WALL_PRESSURE")
    assert urgency in ("HIGH", "MEDIUM")


def test_build_fallback_coach_commentary():
    metrics = {
        "last_price": 4.45,
        "ema9": 4.38,
        "dist_to_ema9_pct": 1.6,
        "psych_wall": 4.50,
        "dist_to_psych_cents": 5,
        "vol_dryup_pct": 55.0,
        "pullback_count": 3,
        "vwap": 4.30,
    }
    commentary = build_fallback_coach_commentary("CRE", metrics, "BULL_FLAG_COILING")
    assert "CRE" in commentary["callout"]
    assert "4.50" in commentary["callout"]
    assert "Stop-loss" in commentary["actionable_play"]


def test_get_tape_coach_analysis():
    clear_tape_cache()
    mock_transport = MagicMock()
    mock_transport.chat.return_value = '{"callout": "CRE coiling near $4.50 psych wall.", "actionable_play": "Buy on break of $4.50."}'

    candles = [
        {"o": 4.0, "h": 4.5, "l": 3.9, "c": 4.45, "v": 50000},
        {"o": 4.45, "h": 4.46, "l": 4.40, "c": 4.42, "v": 15000},
        {"o": 4.42, "h": 4.43, "l": 4.39, "c": 4.40, "v": 10000},
    ]

    res = get_tape_coach_analysis("CRE", candles=candles, transport=mock_transport)
    assert res["ticker"] == "CRE"
    assert res["callout"] == "CRE coiling near $4.50 psych wall."
    assert res["actionable_play"] == "Buy on break of $4.50."
    assert res["psych_wall"] == 4.50

    # Test cache hit (mock not called again)
    res_cached = get_tape_coach_analysis("CRE")
    assert res_cached["ticker"] == "CRE"
    assert mock_transport.chat.call_count == 1

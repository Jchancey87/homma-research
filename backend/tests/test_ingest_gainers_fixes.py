"""Unit tests for ingest_gainers.py timezone, historical slice, and Polygon 429 retry fixes."""
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from jobs.ingest_gainers import _enrich_metrics, _get_polygon_grouped_daily


def _ms(dt_str: str) -> int:
    """Convert ISO-8601 UTC string to epoch milliseconds."""
    return int(datetime.fromisoformat(dt_str.replace("Z", "+00:00")).timestamp() * 1000)


def test_enrich_metrics_est_dst_and_multiday_1min_filter():
    """Verify EST (Nov, UTC-5) premarket/regular split and strict target_date filtering."""
    # Nov 10, 2026 is EST (UTC-5):
    # - 14:15Z = 09:15 EST (premarket)
    # - 14:30Z = 09:30 EST (regular open — would be misclassified if hardcoded UTC-4!)
    # - 15:00Z = 10:00 EST (regular)
    # - Nov 9 candle should be excluded completely
    min_candles = [
        {"datetime": _ms("2026-11-09T14:00:00Z"), "open": 50.0, "high": 99.0, "low": 40.0, "close": 50.0, "volume": 999999},
        {"datetime": _ms("2026-11-10T14:15:00Z"), "open": 5.0, "high": 5.4, "low": 4.9, "close": 5.2, "volume": 1000},
        {"datetime": _ms("2026-11-10T14:30:00Z"), "open": 5.3, "high": 5.6, "low": 5.2, "close": 5.5, "volume": 5000},
        {"datetime": _ms("2026-11-10T15:00:00Z"), "open": 5.5, "high": 6.0, "low": 5.4, "close": 5.9, "volume": 5000},
    ]

    with patch("jobs.ingest_gainers.get_price_history_every_minute", return_value=min_candles), \
         patch("jobs.ingest_gainers.get_price_history_every_day", return_value=[]):
        metrics = _enrich_metrics("TEST", "2026-11-10")

    # Premarket should only include the 09:15 EST candle (NOT Nov 9's high=99.0 and NOT 09:30 EST)
    assert metrics["premarket_high"] == 5.4
    assert metrics["premarket_low"] == 4.9
    assert metrics["premarket_volume"] == 1000.0
    assert metrics["pct_above_vwap"] is not None


def test_enrich_metrics_historical_daily_slice():
    """Verify ATR-14 and SMA-20 are computed strictly up to target_date, ignoring future days."""
    daily_candles = []
    # 25 days up to 2026-10-25 with close=10.0, high=11.0, low=9.0 -> SMA20=10.0, ATR14=2.0
    for day in range(1, 26):
        daily_candles.append({
            "datetime": _ms(f"2026-10-{day:02d}T16:00:00Z"),
            "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.0, "volume": 100000,
        })
    # Future days with huge prices that must be excluded when target_date='2026-10-25'
    for day in range(26, 31):
        daily_candles.append({
            "datetime": _ms(f"2026-10-{day:02d}T16:00:00Z"),
            "open": 500.0, "high": 600.0, "low": 400.0, "close": 500.0, "volume": 100000,
        })

    with patch("jobs.ingest_gainers.get_price_history_every_minute", return_value=[]), \
         patch("jobs.ingest_gainers.get_price_history_every_day", return_value=daily_candles):
        metrics = _enrich_metrics("TEST", "2026-10-25")

    assert metrics["sma_20"] == 10.0
    assert metrics["atr_14"] == 2.0


def test_polygon_grouped_daily_retries_on_429():
    """Verify _get_polygon_grouped_daily retries on 429 and returns parsed results on 200."""
    resp_429 = MagicMock(status_code=429)
    resp_200 = MagicMock(status_code=200)
    resp_200.json.return_value = {"results": [{"T": "AAPL", "c": 200.0}]}

    with patch.dict("os.environ", {"POLYGON_API_KEY": "test_key"}), \
         patch("httpx.get", side_effect=[resp_429, resp_200]) as mock_get, \
         patch("time.sleep") as mock_sleep:
        out = _get_polygon_grouped_daily("2026-11-25")

    assert "AAPL" in out
    assert mock_get.call_count == 2
    mock_sleep.assert_called_once()

"""
backend/tests/test_alert_charts.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit and integration tests for alert_chart_service and ts_alerts chart generation endpoints:
  - Synthetic chart creation & candles generation
  - Level lines (trigger_price, stop_price) and vertical alert line
  - DB insertion mock (chart_captures & chart_tags)
  - Missing alert charts scanning & generation
  - FastAPI endpoints for alert chart generation
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_app.db import get_db
from fastapi_app.routers.ts_alerts import router as ts_alerts_router
from services.alert_chart_service import (
    create_synthetic_alert_candles,
    generate_alert_chart,
    generate_missing_alert_charts,
)
from validation import EASTERN_TZ


# ---------------------------------------------------------------------------
# Test Fixtures & Helpers
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_db_conn():
    """Create a mock database connection returning predefined rows."""
    conn = MagicMock()
    cursor = MagicMock()
    conn.execute.return_value = cursor
    conn.cursor.return_value = cursor
    cursor.fetchone.return_value = {"id": 101}
    cursor.fetchall.return_value = []
    return conn


@pytest.fixture
def mock_async_db():
    """Create an AsyncMock connection for asyncpg router dependencies."""
    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value=None)
    conn.fetchval = AsyncMock(return_value=None)
    conn.fetch = AsyncMock(return_value=[])
    conn.execute = AsyncMock(return_value="INSERT 0 1")
    return conn


@pytest.fixture
def test_app(mock_async_db):
    """FastAPI app with ts_alerts router and overridden get_db dependency."""
    app = FastAPI()
    app.include_router(ts_alerts_router, prefix="/api")

    async def _mock_get_db():
        yield mock_async_db

    app.dependency_overrides[get_db] = _mock_get_db
    return app


# ---------------------------------------------------------------------------
# 1. Synthetic Candle Generation Tests
# ---------------------------------------------------------------------------

def test_create_synthetic_alert_candles():
    """Verify synthetic candles generator creates expected OHLCV DataFrame."""
    alert_time = datetime(2026, 8, 6, 10, 30, tzinfo=EASTERN_TZ)
    trigger_price = 12.50
    stop_price = 11.80

    df = create_synthetic_alert_candles(
        alert_time_et=alert_time,
        trigger_price=trigger_price,
        stop_price=stop_price,
        num_bars=60,
        interval_minutes=5,
    )

    assert isinstance(df, pd.DataFrame)
    assert len(df) == 60
    for col in ["Open", "High", "Low", "Close", "Volume"]:
        assert col in df.columns

    # Verify Eastern timezone
    assert df.index.tz is not None
    # High of breakout bar should reach trigger_price
    assert df["High"].max() >= trigger_price
    # Volume spike should be present
    assert df["Volume"].max() > df["Volume"].mean()


# ---------------------------------------------------------------------------
# 2. Chart Generation & Level Lines Tests
# ---------------------------------------------------------------------------

def test_generate_alert_chart_synthetic(tmp_path, mock_db_conn):
    """Test generating chart from synthetic candles and saving PNG to storage."""
    alert_time = datetime(2026, 8, 6, 9, 45, tzinfo=EASTERN_TZ)
    storage_dir = str(tmp_path / "charts")

    result = generate_alert_chart(
        symbol="TSLA",
        alert_time=alert_time,
        trigger_price=220.00,
        stop_price=214.50,
        alert_type="BREAKOUT",
        storage_dir=storage_dir,
        conn=mock_db_conn,
    )

    assert result["chart_id"] == 101
    assert os.path.exists(result["filepath"])
    assert result["filename"] == "alert_TSLA_20260806_094500.png"
    assert os.path.getsize(result["filepath"]) > 1000  # Valid PNG image size

    # Verify DB insertion call
    assert mock_db_conn.execute.called
    call_args = mock_db_conn.execute.call_args[0]
    sql = call_args[0]
    params = call_args[1]
    assert "INSERT INTO public.chart_captures" in sql
    assert params[0] == "TSLA"
    assert params[1] == "2026-08-06"
    assert params[2] == "5m"
    assert params[3] == result["filepath"]
    assert params[4] == "BREAKOUT"
    assert params[5] == 8
    assert params[6] == '["BREAKOUT"]'
    assert "220.00" in params[7]
    assert "214.50" in params[7]


def test_generate_alert_chart_without_stop_price(tmp_path, mock_db_conn):
    """Test generating chart when stop_price is None."""
    alert_time = datetime(2026, 8, 6, 14, 15, tzinfo=EASTERN_TZ)
    storage_dir = str(tmp_path / "charts")

    result = generate_alert_chart(
        symbol="AAPL",
        alert_time=alert_time,
        trigger_price=185.00,
        stop_price=None,
        alert_type="VOLUME_SPIKE",
        storage_dir=storage_dir,
        conn=mock_db_conn,
    )

    assert result["chart_id"] == 101
    assert os.path.exists(result["filepath"])
    assert result["filename"] == "alert_AAPL_20260806_141500.png"

    # Verify DB insertion does not mention stop price in notes
    call_args = mock_db_conn.execute.call_args[0]
    params = call_args[1]
    assert "stop @" not in params[7]
    assert params[4] == "VOLUME_SPIKE"


def test_generate_alert_chart_with_custom_df(tmp_path, mock_db_conn):
    """Test generating chart with user-supplied DataFrame."""
    dates = pd.date_range("2026-08-06 09:30", periods=40, freq="5min", tz=EASTERN_TZ)
    df = pd.DataFrame(
        {
            "Open": np.linspace(10, 15, 40),
            "High": np.linspace(10.5, 15.5, 40),
            "Low": np.linspace(9.8, 14.8, 40),
            "Close": np.linspace(10.2, 15.2, 40),
            "Volume": np.random.randint(1000, 5000, 40),
        },
        index=dates,
    )
    alert_time = dates[15]
    storage_dir = str(tmp_path / "charts")

    result = generate_alert_chart(
        symbol="TEST",
        alert_time=alert_time,
        trigger_price=12.50,
        stop_price=11.50,
        df=df,
        storage_dir=storage_dir,
        conn=mock_db_conn,
    )

    assert os.path.exists(result["filepath"])
    assert os.path.getsize(result["filepath"]) > 1000


# ---------------------------------------------------------------------------
# 3. Missing Alert Charts Generation Tests
# ---------------------------------------------------------------------------

def test_generate_missing_alert_charts(tmp_path):
    """Test scanning screener_alerts and batch generating missing charts."""
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_conn.execute.return_value = mock_cursor

    alert_rows = [
        {
            "id": 1,
            "symbol": "AMD",
            "alert_time": datetime(2026, 8, 6, 9, 35, tzinfo=timezone.utc),
            "trigger_price": 140.0,
            "stop_price": 136.0,
            "alert_type": "BREAKOUT",
            "source": "tradestation",
        },
        {
            "id": 2,
            "symbol": "INTC",
            "alert_time": datetime(2026, 8, 6, 10, 15, tzinfo=timezone.utc),
            "trigger_price": 32.5,
            "stop_price": 31.0,
            "alert_type": "VOLUME_SPIKE",
            "source": "tradestation",
        },
    ]

    # First fetchall returns alert_rows for missing alerts query
    # Subsequent fetchone calls return mock id for insert
    mock_cursor.fetchall.return_value = alert_rows
    mock_cursor.fetchone.return_value = {"id": 88}

    storage_dir = str(tmp_path / "charts")
    summary = generate_missing_alert_charts(
        limit=5,
        source="tradestation",
        storage_dir=storage_dir,
        conn=mock_conn,
    )

    assert summary["generated"] == 2
    assert len(summary["charts"]) == 2
    assert summary["charts"][0]["chart_id"] == 88
    assert summary["charts"][1]["chart_id"] == 88
    assert os.path.exists(summary["charts"][0]["filepath"])
    assert os.path.exists(summary["charts"][1]["filepath"])


# ---------------------------------------------------------------------------
# 4. FastAPI Router Integration Tests
# ---------------------------------------------------------------------------

def test_router_generate_chart_for_alert_success(test_app, mock_async_db, tmp_path):
    """Test POST /api/ts-alerts/{alert_id}/generate-chart when alert exists."""
    client = TestClient(test_app)

    # Asyncpg connection mock
    mock_alert_row = {
        "id": 42,
        "symbol": "NVDA",
        "alert_time": datetime(2026, 8, 6, 9, 45, tzinfo=timezone.utc),
        "trigger_price": 125.50,
        "stop_price": 122.00,
        "alert_type": "BREAKOUT",
    }
    mock_async_db.fetchrow = AsyncMock(return_value=mock_alert_row)

    mock_chart = {
        "chart_id": 101,
        "filepath": str(tmp_path / "alert_NVDA_20260806_094500.png"),
        "filename": "alert_NVDA_20260806_094500.png",
    }
    with patch("fastapi_app.routers.ts_alerts.generate_alert_chart", return_value=mock_chart):
        resp = client.post("/api/ts-alerts/42/generate-chart")

    assert resp.status_code == 200
    data = resp.json()
    assert data["chart_id"] == 101
    assert data["filename"] == "alert_NVDA_20260806_094500.png"


def test_router_generate_chart_for_alert_not_found(test_app, mock_async_db):
    """Test POST /api/ts-alerts/{alert_id}/generate-chart returns 404 if alert missing."""
    client = TestClient(test_app)
    mock_async_db.fetchrow = AsyncMock(return_value=None)

    resp = client.post("/api/ts-alerts/9999/generate-chart")
    assert resp.status_code == 404
    assert "not found" in resp.json()["detail"].lower()


def test_router_generate_missing_charts_endpoint(test_app, tmp_path):
    """Test POST /api/ts-alerts/generate-missing-charts endpoint."""
    client = TestClient(test_app)

    mock_summary = {
        "generated": 3,
        "charts": [
            {"chart_id": 1, "filepath": "/tmp/1.png", "filename": "1.png"},
            {"chart_id": 2, "filepath": "/tmp/2.png", "filename": "2.png"},
            {"chart_id": 3, "filepath": "/tmp/3.png", "filename": "3.png"},
        ],
        "errors": [],
    }

    with patch("fastapi_app.routers.ts_alerts.generate_missing_alert_charts", return_value=mock_summary):
        resp = client.post("/api/ts-alerts/generate-missing-charts?limit=3")

    assert resp.status_code == 200
    data = resp.json()
    assert data["generated"] == 3
    assert len(data["charts"]) == 3


def test_router_generate_missing_charts_background(test_app):
    """Test POST /api/ts-alerts/generate-missing-charts?background=true."""
    client = TestClient(test_app)

    with patch("fastapi_app.routers.ts_alerts.generate_missing_alert_charts") as mock_gen:
        resp = client.post("/api/ts-alerts/generate-missing-charts?background=true&limit=5")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "queued"
        assert data["limit"] == 5
        assert mock_gen.called


def test_router_import_json_with_generate_charts_flag(test_app, mock_async_db):
    """Test POST /api/ts-alerts/import/json with generate_charts=true triggers background task."""
    client = TestClient(test_app)
    mock_async_db.fetchval = AsyncMock(return_value=None)  # not a duplicate
    mock_async_db.execute = AsyncMock(return_value="INSERT 0 1")

    body = [
        {
            "symbol": "AMD",
            "alert_type": "BREAKOUT",
            "price": 145.0,
            "time": "2026-08-06 09:30:00",
        }
    ]

    with patch("fastapi_app.routers.ts_alerts.generate_missing_alert_charts") as mock_gen:
        resp = client.post("/api/ts-alerts/import/json?generate_charts=true", json=body)

    assert resp.status_code == 200
    data = resp.json()
    assert data["inserted"] == 1
    assert data["charts_queued"] is True
    # Verify the background task function was scheduled/executed
    assert mock_gen.called

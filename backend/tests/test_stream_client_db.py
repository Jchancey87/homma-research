"""
tests/test_stream_client_db.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Regression tests for SchwabStreamer DB TLS negotiation, DSN log redaction,
and native DATE parameter binding on daily_gainers.
"""
from __future__ import annotations

import logging
import os
import sys
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REPO_ROOT = os.path.dirname(_BACKEND_DIR)
for p in (_BACKEND_DIR, _REPO_ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

from momentum_screener.schwab import stream_client


@pytest.mark.asyncio(loop_scope="session")
async def test_init_db_uses_tls_and_redacts_dsn(monkeypatch, caplog):
    monkeypatch.setenv("DATABASE_URL", "postgresql://journal:supersecretpw@192.168.0.201:5432/trading_journal?sslmode=require")
    monkeypatch.delenv("DB_SSL_MODE", raising=False)

    mock_pool = MagicMock()
    create_pool_mock = AsyncMock(return_value=mock_pool)

    streamer = stream_client.SchwabStreamer()
    with caplog.at_level(logging.INFO, logger=stream_client.__name__):
        with patch.object(stream_client.asyncpg, "create_pool", create_pool_mock):
            await streamer.init_db()

    create_pool_mock.assert_awaited_once()
    kwargs = create_pool_mock.await_args.kwargs
    assert kwargs["dsn"] == "postgres://journal:supersecretpw@192.168.0.201:5432/trading_journal"
    assert kwargs["ssl"] == "require"
    assert "supersecretpw" not in caplog.text
    assert "journal:***@" in caplog.text


@pytest.mark.asyncio(loop_scope="session")
async def test_get_candidate_symbols_passes_date_object_for_daily_gainers():
    streamer = stream_client.SchwabStreamer()

    captured_calls: list[tuple[str, tuple]] = []

    class FakeConn:
        async def fetch(self, query: str, *args):
            captured_calls.append((query, args))
            if "FROM watchlist" in query:
                return [{"ticker": "NVDA", "tags": []}]
            if "FROM daily_gainers" in query:
                return [{"ticker": "GME"}]
            return []

    class FakeAcquire:
        async def __aenter__(self):
            return FakeConn()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    fake_pool = MagicMock()
    fake_pool.acquire.return_value = FakeAcquire()
    streamer.db_pool = fake_pool

    mock_http_client = MagicMock()
    mock_http_client.__aenter__ = AsyncMock(return_value=mock_http_client)
    mock_http_client.__aexit__ = AsyncMock(return_value=False)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"gainers": []}
    mock_http_client.get = AsyncMock(return_value=mock_resp)

    with patch.object(stream_client.httpx, "AsyncClient", return_value=mock_http_client):
        candidates = await streamer.get_candidate_symbols()

    assert "NVDA" in candidates
    assert "GME" in candidates

    daily_gainer_calls = [args for q, args in captured_calls if "FROM daily_gainers" in q]
    assert len(daily_gainer_calls) == 1
    assert isinstance(daily_gainer_calls[0][0], date)

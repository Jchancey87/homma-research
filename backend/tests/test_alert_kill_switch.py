"""
tests/test_alert_kill_switch.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit and integration tests for the live ALERTS_DISABLED kill switch:
  - GET/PUT /api/alert-config/global
  - GET/PUT /api/alert-config/kill-switch
  - fastapi_app.tasks.alerts.is_alerts_disabled()
  - momentum_screener.schwab.stream_client.SchwabStreamer._is_alerts_disabled()
"""
from __future__ import annotations

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REPO_ROOT = os.path.dirname(_BACKEND_DIR)
for p in (_BACKEND_DIR, _REPO_ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

from fastapi_app.db import get_pool
from services import alert_config_service
from services.redis_cache import delete_key, get_json, set_json


async def _snapshot_global_config() -> tuple[bool, dict | str | None]:
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT value FROM alert_configs WHERE key = 'global_config'")
        if row is None:
            return False, None
        return True, row["value"]


async def _restore_global_config(existed: bool, raw_value: dict | str | None) -> None:
    pool = get_pool()
    async with pool.acquire() as conn:
        if not existed:
            await conn.execute("DELETE FROM alert_configs WHERE key = 'global_config'")
        else:
            payload = raw_value if isinstance(raw_value, str) else json.dumps(raw_value)
            await conn.execute(
                """
                INSERT INTO alert_configs (key, value, updated_at)
                VALUES ('global_config', $1::jsonb, NOW())
                ON CONFLICT (key) DO UPDATE
                SET value = EXCLUDED.value, updated_at = NOW()
                """,
                payload,
            )
    alert_config_service._config_cache = None
    alert_config_service._config_cache_time = 0.0


@pytest.mark.asyncio(loop_scope="session")
async def test_global_alert_config_roundtrip(client):
    """GET and PUT /api/alert-config/global return and persist full config dict."""
    existed, orig_val = await _snapshot_global_config()
    orig_redis = get_json(alert_config_service.ALERTS_DISABLED_REDIS_KEY)
    try:
        resp = await client.get("/api/alert-config/global")
        assert resp.status_code == 200
        cfg = resp.json()
        assert isinstance(cfg, dict)
        assert "enabled_alerts" in cfg
        assert "tier_1_threshold" in cfg
        assert isinstance(cfg["alerts_disabled"], bool)

        updated = dict(cfg)
        updated["tier_1_threshold"] = 82
        updated["alerts_disabled"] = True
        put_resp = await client.put("/api/alert-config/global", json=updated)
        assert put_resp.status_code == 200
        body = put_resp.json()
        assert body["status"] == "success"
        assert body["config"]["tier_1_threshold"] == 82
        assert body["config"]["alerts_disabled"] is True

        resp2 = await client.get("/api/alert-config/global")
        assert resp2.status_code == 200
        assert resp2.json()["tier_1_threshold"] == 82
    finally:
        await _restore_global_config(existed, orig_val)
        if orig_redis is None:
            delete_key(alert_config_service.ALERTS_DISABLED_REDIS_KEY)
        else:
            set_json(
                alert_config_service.ALERTS_DISABLED_REDIS_KEY,
                orig_redis,
                alert_config_service.ALERTS_DISABLED_REDIS_TTL,
            )


@pytest.mark.asyncio(loop_scope="session")
async def test_kill_switch_toggle_endpoints(client):
    """GET and PUT /api/alert-config/kill-switch toggle False <-> True cleanly."""
    existed, orig_val = await _snapshot_global_config()
    orig_redis = get_json(alert_config_service.ALERTS_DISABLED_REDIS_KEY)
    try:
        put_live = await client.put("/api/alert-config/kill-switch", json={"alerts_disabled": False})
        assert put_live.status_code == 200
        assert put_live.json() == {"status": "success", "alerts_disabled": False}

        get_live = await client.get("/api/alert-config/kill-switch")
        assert get_live.status_code == 200
        assert get_live.json() == {"alerts_disabled": False}

        put_off = await client.put("/api/alert-config/kill-switch", json={"alerts_disabled": True})
        assert put_off.status_code == 200
        assert put_off.json() == {"status": "success", "alerts_disabled": True}

        get_off = await client.get("/api/alert-config/kill-switch")
        assert get_off.status_code == 200
        assert get_off.json() == {"alerts_disabled": True}
    finally:
        await _restore_global_config(existed, orig_val)
        if orig_redis is None:
            delete_key(alert_config_service.ALERTS_DISABLED_REDIS_KEY)
        else:
            set_json(
                alert_config_service.ALERTS_DISABLED_REDIS_KEY,
                orig_redis,
                alert_config_service.ALERTS_DISABLED_REDIS_TTL,
            )


def test_celery_tasks_is_alerts_disabled_runtime_override():
    """is_alerts_disabled() honors runtime override first, then falls back to ALERTS_DISABLED."""
    from fastapi_app.tasks import alerts as alerts_tasks

    with patch.object(alerts_tasks, "ALERTS_DISABLED", False):
        with patch.object(alerts_tasks, "_get_runtime_alerts_disabled_override", return_value=True):
            assert alerts_tasks.is_alerts_disabled() is True

    with patch.object(alerts_tasks, "ALERTS_DISABLED", True):
        with patch.object(alerts_tasks, "_get_runtime_alerts_disabled_override", return_value=False):
            assert alerts_tasks.is_alerts_disabled() is False

    with patch.object(alerts_tasks, "ALERTS_DISABLED", True):
        with patch.object(alerts_tasks, "_get_runtime_alerts_disabled_override", return_value=None):
            assert alerts_tasks.is_alerts_disabled() is True


def test_schwab_streamer_is_alerts_disabled_precedence():
    """SchwabStreamer._is_alerts_disabled() checks Redis (when live), then global_config, then env."""
    from momentum_screener.schwab import stream_client

    streamer = stream_client.SchwabStreamer()

    # 1. Fallback to module ALERTS_DISABLED when neither Redis nor global_config sets it
    streamer.db_pool = None
    streamer.global_config = {}
    with patch.object(stream_client, "ALERTS_DISABLED", True):
        assert streamer._is_alerts_disabled() is True
    with patch.object(stream_client, "ALERTS_DISABLED", False):
        assert streamer._is_alerts_disabled() is False

    # 2. global_config['alerts_disabled'] overrides module default
    streamer.global_config = {"alerts_disabled": False}
    with patch.object(stream_client, "ALERTS_DISABLED", True):
        assert streamer._is_alerts_disabled() is False

    # 3. Live Redis override takes precedence when db_pool is present
    streamer.db_pool = MagicMock()
    streamer.global_config = {"alerts_disabled": True}
    mock_redis = MagicMock()
    mock_redis.get.return_value = json.dumps({"disabled": False}).encode("utf-8")
    with patch.object(stream_client, "redis_client", mock_redis):
        assert streamer._is_alerts_disabled() is False
        mock_redis.get.assert_called_once_with("alerts:disabled")

"""
Tier 2 verification tests:
- AsyncOpenAI transport, Pydantic structured outputs, multimodal images, XML guardrails, SSE streaming
- Parallel ContinuationAnalyzer execution & speedup
- Unified 1-Click AI Trade Plan SSE stream & cache hit
- Single unified scheduler (celery-beat) with APScheduler disabled in FastAPI
- Redis cache TTL fallback & psycopg2 ThreadedConnectionPool reuse
- Thin RFC-001 market router + Redis-cached market_service
- WebSocket Pub/Sub channels for snapshots, breadth, and LLM jobs
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.llm.schemas import TradePlanSchema
from backend.llm.transport import LLMTransport
from backend.llm.analyzers.continuation_analyzer import ContinuationAnalyzer
from services.trade_plan_service import (
    extract_trade_plan_from_output,
    stream_trade_plan,
)


# ── 1. LLMTransport async, structured outputs, multimodal, streaming ──────────

@pytest.mark.asyncio
async def test_transport_achat_structured_pydantic():
    payload = {
        "ticker": "NVDA",
        "verdict": "GO",
        "setup_grade": "A",
        "conviction_score": 88,
        "catalyst_tier": "Tier 1",
        "catalyst_summary": "Blowout earnings beat + raised guidance",
        "dilution_pipe_risk_score": 1,
        "dilution_pipe_flags": [],
        "key_levels": {
            "entry_trigger": "$140.50 HOD break",
            "stop_loss": "$137.00",
            "invalidation_level": "$135.50 VWAP loss",
            "targets": ["$145.00", "$150.00"],
            "support_levels": ["$138.00"],
            "resistance_levels": ["$142.00"],
            "vwap_context": "Holding above VWAP",
        },
        "bull_case": ["Tier 1 earnings beat"],
        "bear_invalidation": ["Loss of VWAP"],
        "chart_vision_notes": "Tight bull flag on declining pullback volume",
        "execution_plan": "Enter on $140.50 break with stop below $137.",
    }
    resp = MagicMock()
    resp.choices = [MagicMock(message=MagicMock(content=json.dumps(payload)))]
    resp.usage = MagicMock(prompt_tokens=100, completion_tokens=50)

    mock_async_client = MagicMock()
    mock_async_client.chat.completions.create = AsyncMock(return_value=resp)

    transport = LLMTransport(async_client=mock_async_client, max_retries=0)
    result = await transport.achat_structured(
        prompt="<untrusted_news>Earnings beat</untrusted_news>",
        response_model=TradePlanSchema,
        system_prompt="Analyze trade.",
        model_tier="fast",
    )

    assert isinstance(result, TradePlanSchema)
    assert result.verdict == "GO"
    assert result.setup_grade == "A"
    call_kwargs = mock_async_client.chat.completions.create.call_args.kwargs
    assert call_kwargs["response_format"]["type"] == "json_schema"
    # XML untrusted guardrail auto-injected into system prompt
    assert "SECURITY RULE" in call_kwargs["messages"][0]["content"]


@pytest.mark.asyncio
async def test_transport_astream_chat_yields_tokens_and_multimodal():
    async def _fake_stream():
        for tok in ["## Verdict\n", "GO ", "setup."]:
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content=tok))],
                usage=None,
            )

    mock_async_deep = MagicMock()
    mock_async_deep.chat.completions.create = AsyncMock(return_value=_fake_stream())

    transport = LLMTransport(async_deep_client=mock_async_deep, max_retries=0)
    tokens = []
    with patch("backend.llm.transport.Config.DEEP_LLM_API_KEY", "test_deep_key"):
        async for chunk in transport.astream_chat(
            prompt="<untrusted_risk_data>{}</untrusted_risk_data>",
            system_prompt="You are a trader.",
            model_tier="deep",
            images=["data:image/png;base64,iVBORw0KGgo="],
        ):
            tokens.append(chunk)

    assert "".join(tokens) == "## Verdict\nGO setup."
    call_kwargs = mock_async_deep.chat.completions.create.call_args.kwargs
    assert call_kwargs["stream"] is True
    assert "SECURITY RULE" in call_kwargs["messages"][0]["content"]
    user_content = call_kwargs["messages"][1]["content"]
    assert isinstance(user_content, list)
    assert user_content[1]["type"] == "image_url"


# ── 2. Parallel ContinuationAnalyzer ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_continuation_analyzer_runs_tickers_and_bull_bear_in_parallel():
    call_count = 0

    class DelayedAsyncTransport(LLMTransport):
        async def achat(self, prompt: str, system_prompt: str = "", model_tier: str = "fast", **kwargs) -> str:
            nonlocal call_count
            call_count += 1
            await asyncio.sleep(0.06)
            return f"RESP({model_tier}): {prompt.splitlines()[0]}"

    gainers = [
        {"ticker": "AAA", "price": 5.0, "gap_pct": 25.0},  # debate: 2 parallel fast + 1 deep = 2 waves (0.12s)
        {"ticker": "BBB", "price": 8.0, "gap_pct": 30.0},  # debate: runs concurrently with AAA
        {"ticker": "CCC", "price": 3.0, "gap_pct": 10.0},  # single-pass: 1 wave
        {"ticker": "DDD", "price": 4.0, "gap_pct": 12.0},  # single-pass: 1 wave
    ]
    # Serial would be (3 + 3 + 1 + 1 + 1 compiler) * 0.06s = 0.54s
    # Parallel should be ~3 waves (0.06 bull/bear + 0.06 synth + 0.06 compiler) ~= 0.18s
    analyzer = ContinuationAnalyzer(transport=DelayedAsyncTransport(), max_concurrency=6)
    t0 = time.monotonic()
    report, _ = await analyzer.analyze_gainer_continuation_async("2026-11-26", gainers)
    elapsed = time.monotonic() - t0

    assert call_count == 9
    assert elapsed < 0.36, f"Expected parallel execution (<0.36s), took {elapsed:.3f}s"
    # Output order preserved
    assert report.index("AAA") < report.index("BBB") < report.index("CCC") < report.index("DDD")


# ── 3. Unified 1-Click AI Trade Plan SSE ──────────────────────────────────────

def test_extract_trade_plan_from_output_valid_and_fallback():
    valid_text = (
        "## Verdict & Setup Thesis\nStrong breakout setup.\n\n"
        "```json\n"
        '{"ticker": "ABCD", "verdict": "GO", "setup_grade": "B", "conviction_score": 78, '
        '"catalyst_tier": "Tier 1", "dilution_pipe_risk_score": 2}\n'
        "```"
    )
    plan, md = extract_trade_plan_from_output("ABCD", valid_text)
    assert plan.verdict == "GO"
    assert plan.setup_grade == "B"
    assert plan.dilution_pipe_risk_score == 2
    assert "```json" not in md

    fallback_plan, _ = extract_trade_plan_from_output("WXYZ", "## Verdict\nNO-GO toxic offering")
    assert fallback_plan.verdict == "NO_GO"
    assert fallback_plan.ticker == "WXYZ"


@pytest.mark.asyncio
async def test_stream_trade_plan_emits_sse_events_and_caches():
    class FakeStreamingTransport(LLMTransport):
        async def astream_chat(self, **kwargs):
            yield "## Verdict & Setup Thesis\nGreat A-grade setup.\n\n"
            yield '```json\n{"ticker":"NVDA","verdict":"GO","setup_grade":"A","conviction_score":91,"catalyst_tier":"Tier 1","dilution_pipe_risk_score":1}\n```'

    async def fake_gather(sym, target_date, base_url):
        return (
            {"risk": {}, "catalyst": {}, "context": {}, "pipe": {}},
            None,
            "http://test/storage/charts/research/nvda.png",
        )

    events = []
    with patch("services.trade_plan_service.gather_trade_plan_inputs", side_effect=fake_gather), \
         patch("services.trade_plan_service._write_trade_plan_cache", new=AsyncMock(return_value={"cache_id": 42, "version": 1, "created_at": "2026-11-26T12:00:00Z", "expires_at": None})):
        async for frame in stream_trade_plan("nvda", "2026-11-26", transport=FakeStreamingTransport()):
            lines = [l for l in frame.strip().splitlines() if l]
            ev = lines[0].split("event:")[1].strip()
            data = json.loads(lines[1].split("data:", 1)[1].strip())
            events.append((ev, data))

    names = [e[0] for e in events]
    assert "status" in names
    assert "chart" in names
    assert "token" in names
    assert "plan" in names
    assert names[-1] == "done"
    plan_ev = next(d for n, d in events if n == "plan")
    assert plan_ev["plan"]["verdict"] == "GO"
    assert plan_ev["plan"]["setup_grade"] == "A"
    assert plan_ev["cache_id"] == 42


@pytest.mark.asyncio
async def test_stream_trade_plan_cache_hit_skips_llm():
    cached_row = {
        "id": 99,
        "version": 3,
        "model_used": "anthropic/claude-sonnet-4.6",
        "created_at": "2026-11-26T10:00:00Z",
        "expires_at": None,
        "output": json.dumps({
            "plan": {"ticker": "TSLA", "verdict": "WATCH", "setup_grade": "B", "conviction_score": 70},
            "markdown": "## Cached Plan",
            "chart_url": None,
        }),
    }
    events = []
    async for frame in stream_trade_plan("TSLA", cached_row=cached_row, force=False):
        lines = [l for l in frame.strip().splitlines() if l]
        events.append((lines[0].split("event:")[1].strip(), json.loads(lines[1].split("data:", 1)[1].strip())))

    assert any(n == "plan" and d["cached"] is True and d["version"] == 3 for n, d in events)
    assert events[-1] == ("done", {"ok": True, "cached": True})


# ── 4. Single Unified Scheduler (celery-beat) ─────────────────────────────────

def test_single_scheduler_celery_beat_and_no_apscheduler_in_main():
    from fastapi_app.celery_app import celery_app

    schedule = celery_app.conf.beat_schedule
    expected_tasks = {
        "tasks.enrich_watchlist_task",
        "tasks.db_retention_prune",
        "tasks.expire_continuation_picks",
        "tasks.generate_rundown_task",
        "tasks.ingest_rss_feeds",
        "tasks.nightly_gainer_ingest",
        "tasks.nightly_alerts_backfill",
        "tasks.update_continuation_performance",
        "tasks.daily_analysis_report",
        "tasks.llm_jobs_watchdog",
    }
    configured_tasks = {entry["task"] for entry in schedule.values()}
    assert expected_tasks.issubset(configured_tasks)

    main_path = os.path.join(os.path.dirname(__file__), "..", "fastapi_app", "main.py")
    with open(main_path, "r") as f:
        main_src = f.read()
    assert "start_scheduler(" not in main_src


# ── 5. Redis cache fallback & psycopg2 ThreadedConnectionPool ─────────────────

def test_redis_cache_fallback_ttl_and_prefix_clear():
    from services import redis_cache

    redis_cache.clear_fallback_cache()
    with patch.object(redis_cache, "_get_sync_redis", return_value=None):
        redis_cache.set_json("test:k1", {"a": 1}, ttl_seconds=60)
        redis_cache.set_json("test:k2", {"b": 2}, ttl_seconds=60)
        assert redis_cache.get_json("test:k1") == {"a": 1}
        redis_cache.delete_prefix("test:")
        assert redis_cache.get_json("test:k1") is None
        assert redis_cache.get_json("test:k2") is None


def test_database_uses_threaded_connection_pool_and_returns_conn():
    import database

    fake_conn = MagicMock()
    fake_conn.closed = 0
    fake_pool = MagicMock()
    fake_pool.closed = False
    fake_pool.getconn.return_value = fake_conn

    with patch.object(database, "get_pool", return_value=fake_pool):
        with database.get_connection() as conn:
            conn.execute("SELECT 1")

    fake_conn.commit.assert_called_once()
    fake_pool.putconn.assert_called_once_with(fake_conn, close=False)
    fake_conn.close.assert_not_called()


# ── 6. Thin RFC-001 market router + Redis-cached market_service ───────────────

def test_market_router_is_thin_rfc001():
    market_router_path = os.path.join(os.path.dirname(__file__), "..", "fastapi_app", "routers", "market.py")
    with open(market_router_path, "r") as f:
        lines = f.readlines()
    assert len(lines) < 160, f"Expected thin RFC-001 market router (<160 lines), got {len(lines)}"


@pytest.mark.asyncio
async def test_market_service_breadth_uses_redis_cache():
    from services import market_service, redis_cache

    redis_cache.clear_fallback_cache("market:")
    fake_quote = SimpleNamespace(last_price=580.0, change_pct=0.8, volume=10_000_000)

    with patch.object(redis_cache, "_get_async_redis", new=AsyncMock(return_value=None)), \
         patch.object(market_service, "get_live_quotes", new=AsyncMock(return_value={"SPY": fake_quote})) as mock_quotes:
        first = await market_service.get_market_breadth()
        second = await market_service.get_market_breadth()

    assert first["bias"] == "risk_on"
    assert second == first
    mock_quotes.assert_awaited_once()


# ── 7. WebSocket Pub/Sub channels ─────────────────────────────────────────────

def test_websocket_subscribes_to_snapshots_breadth_and_jobs():
    from fastapi_app.websocket_alerts import _REDIS_CHANNELS

    assert "screener:snapshots" in _REDIS_CHANNELS
    assert "market:breadth" in _REDIS_CHANNELS
    assert "llm:jobs" in _REDIS_CHANNELS

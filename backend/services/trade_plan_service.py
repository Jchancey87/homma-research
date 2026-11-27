"""
backend/services/trade_plan_service.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unified 1-Click AI Trade Plan orchestrator.

Gathers Risk, Catalyst, Deep Context, PIPE, and Session Chart data in parallel,
wraps all untrusted external text in XML sandboxes, synthesizes a single coherent
multimodal reasoning pass (including chart vision) via AsyncOpenAI streaming,
validates a structured Go/No-Go TradePlanSchema verdict, and caches the result
in `research_cache` (`report_type='trade_plan'`).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

import asyncpg

from config import Config
from validation import EASTERN_TZ, normalize_ticker
from backend.llm.sanitizer import with_injection_guardrail, wrap_untrusted_json
from backend.llm.schemas import KeyLevelsSchema, TradePlanSchema
from backend.llm.transport import LLMTransport

log = logging.getLogger(__name__)

TRADE_PLAN_TTL_HOURS = 12

TRADE_PLAN_SYSTEM = """You are an elite small-cap momentum trading desk strategist and forensic equity analyst.
You are synthesizing a SINGLE, decisive **Go / No-Go Trade Plan** for a solo intraday momentum trader from:
- Fundamental, float, technical SMA/RS, and journal context
- SEC EDGAR dilution, S-3/424B5 shelf, ATM, reverse-split, and PIPE toxicity signals
- News headlines and SEC 8-K catalyst quality
- Multimodal intraday session chart image (if attached)
- Trader's own historical Setup Edge Matrix & post-market Reflection lessons (CITE matching win rate, 15m MFE/MAE, D+1 continuation rate, and any personal avoid_sectors / max_float guardrails explicitly in your verdict!)

Output format requirements (STRICT):
1. First, stream a crisp, high-signal Markdown trade plan with these sections:
   - `## Verdict & Setup Thesis` (2–3 punchy sentences: GO / NO_GO / WATCH and why)
   - `## Catalyst Quality` (Tier 1/2/3 or No-News Pump, durability, freshness)
   - `## Dilution & PIPE Risk Audit` (S-3/424B5/ATM/toxic warrants/reverse splits)
   - `## Key Technical Levels & Chart Vision` (Entry trigger, stop-loss, targets, S/R, VWAP, chart structure)
   - `## Execution & Invalidation Plan` (Exact trigger, sizing posture, bull vs bear invalidation)
2. Immediately at the VERY END of your response, emit ONE fenced JSON block labeled ```json matching this exact schema:
```json
{
  "ticker": "TICKER",
  "verdict": "GO | NO_GO | WATCH",
  "setup_grade": "A | B | C | D | F",
  "conviction_score": 0,
  "catalyst_tier": "Tier 1 / Tier 2 / Tier 3 / No-News",
  "catalyst_summary": "concise catalyst summary",
  "dilution_pipe_risk_score": 0,
  "dilution_pipe_flags": ["flag 1"],
  "key_levels": {
    "entry_trigger": "$X.XX break",
    "stop_loss": "$X.XX",
    "invalidation_level": "$X.XX",
    "targets": ["$X.XX", "$Y.YY"],
    "support_levels": ["$X.XX"],
    "resistance_levels": ["$X.XX"],
    "vwap_context": "Above/Below VWAP"
  },
  "bull_case": ["point 1", "point 2"],
  "bear_invalidation": ["risk 1", "risk 2"],
  "chart_vision_notes": "concise chart pattern & volume note",
  "execution_plan": "1-2 sentence concrete execution plan"
}
```
Be brutally honest on dilution traps and no-news pumps. Never invent SEC filings not present in the provided data."""


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def _sanitize_obj(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _sanitize_obj(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_obj(i) for i in obj]
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    return obj


def _generate_session_chart(ticker: str, target_date: str, base_url: str) -> Tuple[Optional[str], Optional[str]]:
    """Generate a 4-panel intraday chart PNG for multimodal vision analysis."""
    try:
        import yfinance as yf
        from services.chart_data_service import _fetch_intraday_polygon
        from services.chart_service_research import build_session_chart

        bars_df = _fetch_intraday_polygon(ticker, target_date)
        if bars_df is None or bars_df.empty:
            start_dt = datetime.strptime(target_date, "%Y-%m-%d")
            end_dt = start_dt + timedelta(days=1)
            yf_df = yf.download(
                ticker,
                start=start_dt.strftime("%Y-%m-%d"),
                end=end_dt.strftime("%Y-%m-%d"),
                interval="5m",
                prepost=True,
                progress=False,
            )
            if yf_df is not None and not yf_df.empty:
                if hasattr(yf_df.columns, "levels"):
                    yf_df.columns = yf_df.columns.get_level_values(0)
                bars_df = yf_df.rename(
                    columns={
                        "Open": "open",
                        "High": "high",
                        "Low": "low",
                        "Close": "close",
                        "Volume": "volume",
                    }
                )

        if bars_df is None or bars_df.empty:
            return None, None

        storage_dir = os.path.join(Config.STORAGE_PATH, "research")
        os.makedirs(storage_dir, exist_ok=True)
        run_id = uuid.uuid4().hex[:10]
        filepath = build_session_chart(ticker, target_date, bars_df, run_id, storage_dir)
        filename = os.path.basename(filepath)
        chart_url = f"{base_url.rstrip('/')}/storage/charts/research/{filename}" if base_url else f"/storage/charts/research/{filename}"
        return filepath, chart_url
    except Exception as exc:
        log.warning("[trade_plan] Chart generation skipped for %s: %s", ticker, exc)
        return None, None


def _safe_call(fn, *args, label: str = "collector") -> dict:
    try:
        res = fn(*args)
        return res if isinstance(res, dict) else {"data": res}
    except Exception as exc:
        log.warning("[trade_plan] %s failed: %s", label, exc)
        return {"error": str(exc)}


async def gather_trade_plan_inputs(
    ticker: str, target_date: str, base_url: str
) -> Tuple[Dict[str, Any], Optional[str], Optional[str]]:
    """Gather Risk, Catalyst, Context, PIPE, and Session Chart concurrently."""
    from services.risk_service import build_risk_payload
    from services.catalyst_service import build_catalyst_payload
    from services.context_service import build_context_payload
    from services.pipe_service import build_pipe_payload
    from services.edge_analytics_service import build_grounded_journal_memory_sync

    risk_data, catalyst_data, context_data, pipe_data, chart_res = await asyncio.gather(
        asyncio.to_thread(_safe_call, build_risk_payload, ticker, label="risk_service"),
        asyncio.to_thread(_safe_call, build_catalyst_payload, ticker, target_date, label="catalyst_service"),
        asyncio.to_thread(_safe_call, build_context_payload, ticker, label="context_service"),
        asyncio.to_thread(_safe_call, build_pipe_payload, ticker, target_date, label="pipe_service"),
        asyncio.to_thread(_generate_session_chart, ticker, target_date, base_url),
    )

    float_struct = context_data.get("float_structure") if isinstance(context_data, dict) else {}
    sector_ctx = context_data.get("sector_context") if isinstance(context_data, dict) else {}
    float_shares = (float_struct or {}).get("float_shares") if isinstance(float_struct, dict) else None
    sector_name = (sector_ctx or {}).get("sector") if isinstance(sector_ctx, dict) else None
    has_fresh_news = bool(
        isinstance(catalyst_data, dict)
        and any(v == "FRESH" for v in (catalyst_data.get("news_freshness") or {}).values())
    )
    journal_memory = await asyncio.to_thread(
        build_grounded_journal_memory_sync,
        float_shares=float_shares,
        news_fresh=has_fresh_news,
        sector=sector_name,
    )

    chart_path, chart_url = chart_res
    bundle = {
        "risk": _sanitize_obj(risk_data),
        "catalyst": _sanitize_obj(catalyst_data),
        "context": _sanitize_obj(context_data),
        "pipe": _sanitize_obj(pipe_data),
        "journal_edge_memory": journal_memory,
    }
    return bundle, chart_path, chart_url


def extract_trade_plan_from_output(
    ticker: str, full_text: str
) -> Tuple[TradePlanSchema, str]:
    """
    Extract the trailing ```json ... ``` TradePlanSchema block from streamed output,
    returning (validated_plan, clean_markdown). Falls back cleanly if JSON is absent/invalid.
    """
    matches = list(re.finditer(r"```json\s*(\{.*?\})\s*```", full_text, flags=re.DOTALL | re.IGNORECASE))
    clean_md = full_text
    if matches:
        last_match = matches[-1]
        raw_json = last_match.group(1)
        clean_md = (full_text[: last_match.start()] + full_text[last_match.end() :]).strip()
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict):
                parsed.setdefault("ticker", ticker)
                # Normalize verdict variants
                verdict_raw = str(parsed.get("verdict", "WATCH")).upper().replace("-", "_").replace(" ", "_")
                if verdict_raw not in ("GO", "NO_GO", "WATCH"):
                    verdict_raw = "NO_GO" if "NO" in verdict_raw else ("GO" if "GO" in verdict_raw else "WATCH")
                parsed["verdict"] = verdict_raw
                grade_raw = str(parsed.get("setup_grade", "C")).upper()[:1]
                if grade_raw not in ("A", "B", "C", "D", "F"):
                    grade_raw = "C"
                parsed["setup_grade"] = grade_raw
                plan = TradePlanSchema.model_validate(parsed)
                plan.summary_markdown = clean_md
                return plan, clean_md
        except Exception as exc:
            log.warning("[trade_plan] JSON block validation fallback for %s: %s", ticker, exc)

    # Fallback heuristic extraction
    upper = full_text.upper()
    verdict = "NO_GO" if "NO_GO" in upper or "NO-GO" in upper else ("GO" if "VERDICT: GO" in upper else "WATCH")
    plan = TradePlanSchema(
        ticker=ticker,
        verdict=verdict,
        setup_grade="C",
        conviction_score=50,
        catalyst_tier="See Report",
        catalyst_summary="Structured JSON block unavailable; review full streamed report.",
        dilution_pipe_risk_score=5,
        key_levels=KeyLevelsSchema(),
        execution_plan="Review full markdown analysis below.",
        summary_markdown=clean_md,
    )
    return plan, clean_md


def _build_trade_plan_prompt(ticker: str, target_date: str, bundle: Dict[str, Any], has_chart: bool) -> str:
    return (
        f"Ticker: {ticker}\n"
        f"Target Date: {target_date}\n"
        f"Multimodal Intraday Chart Attached: {'YES' if has_chart else 'NO'}\n\n"
        f"### 1. Risk & Dilution Signals\n{wrap_untrusted_json('untrusted_risk_data', bundle['risk'], max_chars=8000)}\n\n"
        f"### 2. Catalyst & 8-K News Signals\n{wrap_untrusted_json('untrusted_catalyst_data', bundle['catalyst'], max_chars=8000)}\n\n"
        f"### 3. Deep Technical & Journal Context\n{wrap_untrusted_json('untrusted_context_data', bundle['context'], max_chars=8000)}\n\n"
        f"### 4. PIPE Financing Signals\n{wrap_untrusted_json('untrusted_pipe_data', bundle['pipe'], max_chars=6000)}\n\n"
        f"### 5. Trader's Historical Journal Edge & Reflection Guardrails\n{bundle.get('journal_edge_memory') or 'No historical edge metrics yet.'}\n\n"
        "Synthesize all signals (citing matching historical journal edge metrics and attached session chart if present) into the unified Go/No-Go Trade Plan now."
    )


async def read_cached_trade_plan(
    conn: asyncpg.Connection, ticker: str, target_date: Optional[str]
) -> Optional[dict]:
    from fastapi_app.db import coerce_date, row_to_dict

    now = datetime.now(timezone.utc)
    if target_date:
        row = await conn.fetchrow(
            """SELECT * FROM research_cache
               WHERE ticker=$1 AND date=$2 AND report_type='trade_plan'
                 AND (expires_at IS NULL OR expires_at > $3)
               ORDER BY created_at DESC LIMIT 1""",
            ticker,
            coerce_date(target_date),
            now,
        )
    else:
        row = await conn.fetchrow(
            """SELECT * FROM research_cache
               WHERE ticker=$1 AND report_type='trade_plan'
                 AND (expires_at IS NULL OR expires_at > $2)
               ORDER BY created_at DESC LIMIT 1""",
            ticker,
            now,
        )
    return row_to_dict(row)


async def _write_trade_plan_cache(
    ticker: str,
    target_date: str,
    plan: TradePlanSchema,
    markdown: str,
    chart_url: Optional[str],
    model_used: str,
) -> Optional[dict]:
    try:
        from fastapi_app.db import coerce_date, get_pool

        pool = get_pool()
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(hours=TRADE_PLAN_TTL_HOURS)
        payload = json.dumps(
            {
                "plan": plan.model_dump(exclude={"summary_markdown"}),
                "markdown": markdown,
                "chart_url": chart_url,
                "model_used": model_used,
            }
        )
        async with pool.acquire() as conn:
            max_v = await conn.fetchval(
                "SELECT COALESCE(MAX(version), 0) FROM research_cache WHERE ticker=$1 AND report_type='trade_plan'",
                ticker,
            )
            version = int(max_v or 0) + 1
            row = await conn.fetchrow(
                """INSERT INTO research_cache
                   (ticker, date, report_type, version, output, model_used, job_id, created_at, expires_at)
                   VALUES ($1, $2, 'trade_plan', $3, $4, $5, NULL, $6, $7)
                   RETURNING id, version, created_at, expires_at""",
                ticker,
                coerce_date(target_date),
                version,
                payload,
                model_used,
                now,
                expires_at,
            )
            return {
                "cache_id": row["id"],
                "version": row["version"],
                "created_at": row["created_at"].isoformat(),
                "expires_at": row["expires_at"].isoformat() if row["expires_at"] else None,
            }
    except Exception as exc:
        log.warning("[trade_plan] Failed to persist trade_plan cache for %s: %s", ticker, exc)
        return None


async def stream_trade_plan(
    ticker: str,
    date_str: Optional[str] = None,
    *,
    force: bool = False,
    base_url: str = "",
    cached_row: Optional[dict] = None,
    transport: Optional[LLMTransport] = None,
) -> AsyncIterator[str]:
    """
    Async generator yielding SSE frames for the Unified 1-Click AI Trade Plan.
    Events emitted:
      - `status`:   {"stage": "...", "message": "..."}
      - `chart`:    {"chart_url": "..."}
      - `token`:    {"text": "..."}
      - `plan`:     {"plan": {...}, "markdown": "...", "chart_url": ..., "model_used": ..., "cached": bool, ...}
      - `done`:     {"ok": true}
      - `error`:    {"message": "..."}
    """
    sym = normalize_ticker(ticker)
    target_date = (date_str or "").strip() or datetime.now(EASTERN_TZ).strftime("%Y-%m-%d")

    # 1. Fast path: cache hit
    if cached_row and not force:
        try:
            stored = json.loads(cached_row["output"])
            yield _sse("status", {"stage": "cache_hit", "message": f"Loaded cached Trade Plan (v{cached_row['version']})"})
            if stored.get("chart_url"):
                yield _sse("chart", {"chart_url": stored["chart_url"]})
            yield _sse(
                "plan",
                {
                    "plan": stored.get("plan"),
                    "markdown": stored.get("markdown", ""),
                    "chart_url": stored.get("chart_url"),
                    "model_used": stored.get("model_used") or cached_row.get("model_used"),
                    "cached": True,
                    "version": cached_row.get("version"),
                    "cache_id": cached_row.get("id"),
                    "created_at": str(cached_row.get("created_at")),
                    "expires_at": str(cached_row.get("expires_at")) if cached_row.get("expires_at") else None,
                },
            )
            yield _sse("done", {"ok": True, "cached": True})
            return
        except Exception as exc:
            log.warning("[trade_plan] Cache parse failed for %s, regenerating: %s", sym, exc)

    # 2. Gather Risk + Catalyst + Context + PIPE + Chart in parallel
    yield _sse(
        "status",
        {
            "stage": "gathering",
            "message": f"Gathering Risk, Catalyst, Deep Context, PIPE & session chart for {sym} in parallel…",
        },
    )
    try:
        bundle, chart_path, chart_url = await gather_trade_plan_inputs(sym, target_date, base_url)
    except Exception as exc:
        yield _sse("error", {"message": f"Data gathering failed: {exc}"})
        return

    if chart_url:
        yield _sse("chart", {"chart_url": chart_url})

    yield _sse(
        "status",
        {
            "stage": "streaming",
            "message": "Synthesizing unified Go/No-Go Trade Plan"
            + (" with chart vision…" if chart_path else "…"),
        },
    )

    # 3. Single coherent multimodal streaming LLM pass
    llm = transport or LLMTransport()
    prompt = _build_trade_plan_prompt(sym, target_date, bundle, has_chart=bool(chart_path))
    system_prompt = with_injection_guardrail(TRADE_PLAN_SYSTEM)
    model_used = Config.DEEP_LLM_MODEL if Config.DEEP_LLM_API_KEY else Config.LLM_MODEL
    images = [chart_path] if chart_path else None

    chunks: List[str] = []
    try:
        async for token in llm.astream_chat(
            prompt=prompt,
            system_prompt=system_prompt,
            model_tier="deep",
            temperature=0.3,
            max_tokens=3000,
            images=images,
        ):
            chunks.append(token)
            yield _sse("token", {"text": token})
    except Exception as exc:
        log.error("[trade_plan] Streaming failed for %s: %s", sym, exc)
        yield _sse("error", {"message": f"AI synthesis failed: {exc}"})
        return

    full_text = "".join(chunks)
    plan, clean_md = extract_trade_plan_from_output(sym, full_text)
    meta = await _write_trade_plan_cache(sym, target_date, plan, clean_md, chart_url, model_used)

    yield _sse(
        "plan",
        {
            "plan": plan.model_dump(exclude={"summary_markdown"}),
            "markdown": clean_md,
            "chart_url": chart_url,
            "model_used": model_used,
            "cached": False,
            "version": meta.get("version") if meta else None,
            "cache_id": meta.get("cache_id") if meta else None,
            "created_at": meta.get("created_at") if meta else datetime.now(timezone.utc).isoformat(),
            "expires_at": meta.get("expires_at") if meta else None,
        },
    )
    yield _sse("done", {"ok": True, "cached": False})

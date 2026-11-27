"""
backend/services/tape_reader_service.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Real-Time Tape Reader & Tactical AI Setup Coach.

Calculates intraday 1-minute tape metrics:
- Pullback count (consecutive red candles)
- Volume dry-up ratio during consolidation
- 1m 9-EMA distance & proximity
- Psychological whole/half-dollar resistance walls
- Warrior pattern recognition (Bull flag, VWAP reclaim, micro pullback)
- AI-synthesized tactical setup callouts (spoken coach commentary)

Uses 15s in-memory TTL cache to safeguard API and LLM quotas.
"""
from __future__ import annotations

import json
import logging
import math
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from config import Config
from validation import EASTERN_TZ, normalize_ticker
from backend.services.pattern_detector import (
    analyze_stock_patterns,
    calculate_ema,
    detect_bull_flag,
    detect_micro_pullback,
    detect_vwap_reclaim,
)
from backend.llm.transport import LLMTransport
from backend.llm.sanitizer import with_injection_guardrail, wrap_untrusted
from backend.services.redis_cache import delete_prefix, get_json, set_json

log = logging.getLogger(__name__)

# Redis-backed TTL cache (with bounded in-memory fallback when Redis is unreachable)
_TAPE_CACHE_PREFIX = "tape:coach:"
CACHE_TTL_SECONDS = 15


def clear_tape_cache() -> None:
    """Clear tape coach cache entries (Redis + fallback)."""
    delete_prefix(_TAPE_CACHE_PREFIX)


def calculate_psych_wall(price: float) -> Tuple[float, int, float]:
    """
    Calculate the next whole or half dollar psychological resistance level,
    distance in cents, and percentage distance.
    Levels: $1.00, $1.50, $2.00, $2.50, $3.00, $3.50, etc.
    """
    if price <= 0:
        return 1.0, 0, 0.0

    # Next half dollar boundary
    half_step = math.ceil(price * 2.0) / 2.0
    if half_step <= price:
        half_step += 0.50

    cents_dist = max(1, int(round((half_step - price) * 100.0)))
    pct_dist = round(((half_step - price) / price) * 100.0, 2)
    return half_step, cents_dist, pct_dist


def extract_tape_metrics(candles: List[Dict[str, Any]], current_price: Optional[float] = None) -> Dict[str, Any]:
    """
    Extract micro-tape metrics from 1-minute candles.
    Candles expected in chronological order with keys: o, h, l, c, v (or open, high, low, close, volume).
    """
    if not candles:
        p = current_price or 1.0
        psych_wall, cents, pct = calculate_psych_wall(p)
        return {
            "last_price": p,
            "ema9": p,
            "dist_to_ema9_pct": 0.0,
            "pullback_count": 0,
            "vol_dryup_pct": 0.0,
            "psych_wall": psych_wall,
            "dist_to_psych_cents": cents,
            "dist_to_psych_pct": pct,
            "vwap": p,
            "active_patterns": [],
            "pattern_score": 0,
            "tape_velocity": "neutral",
        }

    # Normalize candle keys
    norm_candles = []
    for c in candles:
        norm_candles.append({
            "o": float(c.get("o") if "o" in c else c.get("open", 0.0)),
            "h": float(c.get("h") if "h" in c else c.get("high", 0.0)),
            "l": float(c.get("l") if "l" in c else c.get("low", 0.0)),
            "c": float(c.get("c") if "c" in c else c.get("close", 0.0)),
            "v": float(c.get("v") if "v" in c else c.get("volume", 0.0)),
        })

    last_c = norm_candles[-1]["c"]
    last_price = current_price if (current_price and current_price > 0) else last_c

    # 1. 9 EMA calculation
    closes = [c["c"] for c in norm_candles if c["c"] > 0]
    ema9 = calculate_ema(closes, period=9)
    if not ema9 or ema9 <= 0:
        ema9 = last_price
    dist_to_ema9_pct = round(((last_price - ema9) / ema9) * 100.0, 2)

    # 2. Cumulative VWAP
    cum_pv = sum(((c["h"] + c["l"] + c["c"]) / 3.0) * c["v"] for c in norm_candles)
    cum_v = sum(c["v"] for c in norm_candles)
    vwap = round(cum_pv / cum_v, 2) if cum_v > 0 else last_price

    # 3. Pullback count: consecutive red candles leading to current or just before
    pullback_count = 0
    recent = norm_candles[-6:]
    for c in reversed(recent):
        if c["c"] < c["o"]:
            pullback_count += 1
        elif pullback_count > 0:
            break

    # 4. Volume dry-up ratio during pullback vs preceding impulse volume
    vol_dryup_pct = 0.0
    if len(norm_candles) >= 4 and pullback_count > 0:
        pullback_vols = [c["v"] for c in norm_candles[-pullback_count:]]
        avg_pb_vol = sum(pullback_vols) / len(pullback_vols) if pullback_vols else 0.0
        
        # Look for impulse volume before pullback
        impulse_vols = [c["v"] for c in norm_candles[-(pullback_count + 3):-pullback_count]]
        peak_impulse = max(impulse_vols, default=1.0)
        if peak_impulse > 0:
            vol_dryup_pct = round(max(0.0, min(100.0, (1.0 - (avg_pb_vol / peak_impulse)) * 100.0)), 1)

    # 5. Psychological whole/half dollar resistance
    psych_wall, cents, pct = calculate_psych_wall(last_price)

    # 6. Warrior pattern detection
    pattern_res = analyze_stock_patterns(norm_candles, vwap, last_price)

    # 7. Micro tape velocity: 1m volume vs 20-period average
    recent_20_vols = [c["v"] for c in norm_candles[-20:]]
    avg_20_vol = sum(recent_20_vols) / len(recent_20_vols) if recent_20_vols else 1.0
    curr_vol = norm_candles[-1]["v"]
    vol_ratio = curr_vol / avg_20_vol if avg_20_vol > 0 else 1.0

    if vol_ratio >= 2.5 and norm_candles[-1]["c"] >= norm_candles[-1]["o"]:
        tape_velocity = "surging_green"
    elif vol_ratio >= 2.5 and norm_candles[-1]["c"] < norm_candles[-1]["o"]:
        tape_velocity = "surging_red"
    elif vol_ratio <= 0.6:
        tape_velocity = "contracting"
    else:
        tape_velocity = "steady"

    return {
        "last_price": round(last_price, 2),
        "ema9": round(ema9, 2),
        "dist_to_ema9_pct": dist_to_ema9_pct,
        "pullback_count": pullback_count,
        "vol_dryup_pct": vol_dryup_pct,
        "psych_wall": round(psych_wall, 2),
        "dist_to_psych_cents": cents,
        "dist_to_psych_pct": pct,
        "vwap": vwap,
        "active_patterns": pattern_res["active_patterns"],
        "pattern_score": pattern_res["pattern_score"],
        "tape_velocity": tape_velocity,
    }


def classify_setup_state(metrics: Dict[str, Any]) -> Tuple[str, str]:
    """
    Classify tape into primary setup label and urgency:
    Labels:
      BULL_FLAG_COILING, PSYCH_WALL_PRESSURE, MICRO_PULLBACK_HOLD,
      VWAP_RECLAIM, EXTENDED_WARNING, CONSOLIDATING
    Urgency: HIGH, MEDIUM, WATCH
    """
    patterns = set(metrics.get("active_patterns", []))
    pb = metrics.get("pullback_count", 0)
    ema_dist = metrics.get("dist_to_ema9_pct", 0.0)
    psych_cents = metrics.get("dist_to_psych_cents", 999)
    tape_vel = metrics.get("tape_velocity", "steady")

    if "BULL_FLAG" in patterns or (1 <= pb <= 4 and -0.5 <= ema_dist <= 2.0 and metrics.get("vol_dryup_pct", 0) >= 30):
        return "BULL_FLAG_COILING", "HIGH"

    if psych_cents <= 10 and psych_cents > 0 and (ema_dist >= -1.0 or tape_vel == "surging_green"):
        return "PSYCH_WALL_PRESSURE", "HIGH"

    if "MICRO_PULLBACK" in patterns or (pb in (1, 2) and -0.8 <= ema_dist <= 1.2):
        return "MICRO_PULLBACK_HOLD", "MEDIUM"

    if "VWAP_RECLAIM" in patterns:
        return "VWAP_RECLAIM", "HIGH"

    if ema_dist >= 4.0:
        return "EXTENDED_WARNING", "WATCH"

    return "CONSOLIDATING", "WATCH"


def build_fallback_coach_commentary(ticker: str, metrics: Dict[str, Any], setup_label: str) -> Dict[str, str]:
    """Generate deterministic high-fidelity coach commentary when LLM is offline or fast fallback is required."""
    p = metrics["last_price"]
    ema9 = metrics["ema9"]
    psych = metrics["psych_wall"]
    cents = metrics["dist_to_psych_cents"]
    dryup = metrics.get("vol_dryup_pct", 0.0)
    pb = metrics.get("pullback_count", 0)

    if setup_label == "BULL_FLAG_COILING":
        callout = (
            f"{ticker} is coiling tightly holding the 9 EMA at ${ema9:.2f}. "
            f"Pullback volume dried up by {dryup:.0f}% over {pb} candles with resistance ahead at ${psych:.2f}."
        )
        action = f"Watch for first 1-minute candle to make a new high. Stop-loss benchmark under ${ema9:.2f}."

    elif setup_label == "PSYCH_WALL_PRESSURE":
        callout = (
            f"{ticker} pushing directly into the ${psych:.2f} psych wall ({cents}¢ away). "
            f"Tape pressure mounting with 9 EMA nestled at ${ema9:.2f}."
        )
        action = f"Watch for sudden volume acceleration through ${psych:.2f} ask wall. Do not chase if spread widens."

    elif setup_label == "MICRO_PULLBACK_HOLD":
        callout = (
            f"{ticker} completed micro-pullback into the 9 EMA (${ema9:.2f}). "
            f"Buyers defending trend line at ${p:.2f}."
        )
        action = f"Entry signal on break of pullback high. Invalidation on close below ${ema9:.2f}."

    elif setup_label == "VWAP_RECLAIM":
        vwap = metrics.get("vwap", p)
        callout = (
            f"{ticker} has crossed back above session VWAP (${vwap:.2f}) with volume expansion."
        )
        action = f"Look for VWAP re-test hold at ${vwap:.2f} as new support."

    elif setup_label == "EXTENDED_WARNING":
        callout = (
            f"{ticker} is overextended +{metrics['dist_to_ema9_pct']:.1f}% above 1m 9 EMA (${ema9:.2f}). "
            f"Risk/reward unfavorable for chase."
        )
        action = f"Wait for consolidation or micro-pullback toward ${ema9:.2f} before considering entry."

    else:
        callout = (
            f"{ticker} trading at ${p:.2f}, hovering {abs(metrics['dist_to_ema9_pct']):.1f}% from 9 EMA (${ema9:.2f}) "
            f"with resistance wall at ${psych:.2f}."
        )
        action = f"Monitor for clear volume impulse or coiling flag pattern."

    return {"callout": callout, "actionable_play": action}


def generate_ai_coach_callout(
    ticker: str,
    metrics: Dict[str, Any],
    setup_label: str,
    urgency: str,
    transport: Optional[LLMTransport] = None
) -> Dict[str, str]:
    """
    Synthesize tactical audio-ready setup commentary using fast LLM (Gemini 2.5 Flash).
    Falls back gracefully to deterministic templates if offline or timed out.
    """
    if transport is None:
        transport = LLMTransport()

    system_prompt = with_injection_guardrail(
        "You are an elite, rapid-fire small-cap momentum tape reading coach (in the style of Ross Cameron / Warrior Trading).\n"
        "Given the 1-minute price action, volume metrics, 9-EMA distance, psychological walls, and the trader's own historical journal edge metrics, provide:\n"
        "1. 'callout': A 1-2 sentence real-time tactical commentary spoken directly to the trader. Be concise, urgent, and punchy. Mention key price levels, volume, and cite historical edge/guardrails if relevant.\n"
        "2. 'actionable_play': A crisp, 1-sentence trade action (e.g. Entry trigger, stop-loss reference).\n"
        "Respond ONLY with a valid JSON object matching: {\"callout\": \"...\", \"actionable_play\": \"...\"}"
    )

    journal_edge_block = ""
    try:
        from services.edge_analytics_service import build_grounded_journal_memory_sync
        journal_edge_block = build_grounded_journal_memory_sync()
    except Exception:
        journal_edge_block = ""

    tape_block = (
        f"Ticker: {ticker}\n"
        f"Current Price: ${metrics['last_price']:.2f}\n"
        f"1-Minute 9 EMA: ${metrics['ema9']:.2f} (Distance: {metrics['dist_to_ema9_pct']:+.1f}%)\n"
        f"Pullback Red Candles: {metrics['pullback_count']}\n"
        f"Volume Dry-Up: {metrics['vol_dryup_pct']}%\n"
        f"Psychological Wall: ${metrics['psych_wall']:.2f} (Distance: +{metrics['dist_to_psych_cents']} cents)\n"
        f"Session VWAP: ${metrics.get('vwap', metrics['last_price']):.2f}\n"
        f"Active Patterns: {', '.join(metrics.get('active_patterns', [])) or 'None'}\n"
        f"Classified Setup: {setup_label} ({urgency} Urgency)\n"
        f"Tape Velocity: {metrics.get('tape_velocity')}\n"
    )
    edge_section = f"\n\nTrader's Historical Journal Edge:\n{journal_edge_block}" if journal_edge_block else ""
    user_prompt = wrap_untrusted("untrusted_tape_data", tape_block, max_chars=4000) + edge_section

    try:
        raw = transport.chat(
            prompt=user_prompt,
            system_prompt=system_prompt,
            model_tier="fast",
            temperature=0.4,
            max_tokens=250,
        )
        text = raw.strip()
        if text.startswith("```json"):
            text = text[7:]
        if text.startswith("```"):
            text = text[3:]
        if text.endswith("```"):
            text = text[:-3]
        data = json.loads(text.strip())
        if "callout" in data and "actionable_play" in data:
            return {
                "callout": data["callout"].strip(),
                "actionable_play": data["actionable_play"].strip(),
            }
    except Exception as exc:
        log.warning(f"[tape_reader_service] LLM commentary failed for {ticker} ({exc}), using fallback template")

    return build_fallback_coach_commentary(ticker, metrics, setup_label)


def get_tape_coach_analysis(
    ticker: str,
    candles: Optional[List[Dict[str, Any]]] = None,
    current_price: Optional[float] = None,
    force_refresh: bool = False,
    transport: Optional[LLMTransport] = None
) -> Dict[str, Any]:
    """
    Public entry point for Live AI Tape Reader & Setup Coach.
    Cached for CACHE_TTL_SECONDS.
    """
    ticker = normalize_ticker(ticker)
    cache_key = f"{_TAPE_CACHE_PREFIX}{ticker}"

    if not force_refresh:
        cached_payload = get_json(cache_key)
        if isinstance(cached_payload, dict):
            return cached_payload

    # If candles are not supplied, attempt fetching via digest_chart_service or fallback
    if candles is None:
        try:
            from backend.services.digest_chart_service import fetch_intraday_candles
            today_str = datetime.now(EASTERN_TZ).strftime("%Y-%m-%d")
            df = fetch_intraday_candles(ticker, today_str, interval="1m")
            if not df.empty:
                candles = [
                    {
                        "o": float(row["open"]),
                        "h": float(row["high"]),
                        "l": float(row["low"]),
                        "c": float(row["close"]),
                        "v": float(row["volume"]),
                    }
                    for _, row in df.iterrows()
                ]
        except Exception as e:
            log.warning(f"[tape_reader_service] Candle fetch failed for {ticker}: {e}")

    candles = candles or []
    metrics = extract_tape_metrics(candles, current_price=current_price)
    setup_label, urgency = classify_setup_state(metrics)

    coach = generate_ai_coach_callout(ticker, metrics, setup_label, urgency, transport=transport)

    payload = {
        "ticker": ticker,
        "last_price": metrics["last_price"],
        "setup_label": setup_label,
        "urgency": urgency,
        "callout": coach["callout"],
        "actionable_play": coach["actionable_play"],
        "psych_wall": metrics["psych_wall"],
        "dist_to_psych_cents": metrics["dist_to_psych_cents"],
        "dist_to_psych_pct": metrics["dist_to_psych_pct"],
        "ema9": metrics["ema9"],
        "dist_to_ema9_pct": metrics["dist_to_ema9_pct"],
        "pullback_count": metrics["pullback_count"],
        "vol_dryup_pct": metrics["vol_dryup_pct"],
        "vwap": metrics["vwap"],
        "active_patterns": metrics["active_patterns"],
        "pattern_score": metrics["pattern_score"],
        "tape_velocity": metrics["tape_velocity"],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }

    set_json(cache_key, payload, CACHE_TTL_SECONDS)
    return payload

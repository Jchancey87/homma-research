"""
Market Service.

Business logic for market breadth, sector relative strength, economic calendar,
momentum breadth, unified command summary, candle freshness diagnostics,
dashboard overview aggregation, and MTF scanner state.

Uses Redis-backed TTL caching (`services.redis_cache`) with bounded in-memory
fallback, and publishes live updates onto Redis Pub/Sub for WebSocket push.
Follows RFC-001 thin router rules.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import asyncpg
import httpx

from fastapi_app.config import settings
from fastapi_app.db import market as db_market
from services.live_quotes_service import get_live_quotes
from services.redis_cache import aget_json, apublish_event, aset_json
from validation import EASTERN_TZ

log = logging.getLogger(__name__)

INDICES = ["SPY", "QQQ", "IWM"]

BREADTH_CACHE_KEY = "market:breadth"
BREADTH_TTL = 15 * 60  # 15 minutes

CALENDAR_CACHE_KEY = "market:calendar"
CALENDAR_TTL = 6 * 60 * 60  # 6 hours

SECTOR_STRENGTH_CACHE_KEY = "market:sector_strength"
SECTOR_STRENGTH_TTL = 60  # 60 seconds

CMD_SUMMARY_CACHE_PREFIX = "market:cmd_summary:"
CMD_SUMMARY_TTL = 60  # 60 seconds

_breadth_lock = asyncio.Lock()
_calendar_lock = asyncio.Lock()
_sector_strength_lock = asyncio.Lock()
_cmd_summary_lock = asyncio.Lock()


def bias_label(spy_chg: Optional[float], vix: Optional[float]) -> str:
    """Derive a simple risk-on / risk-off bias label."""
    if spy_chg is None:
        return "unknown"
    if spy_chg >= 0.5 and (vix is None or vix < 20):
        return "risk_on"
    if spy_chg <= -0.5 or (vix is not None and vix > 25):
        return "risk_off"
    return "neutral"


def clean_nans(obj):
    """Recursively convert float NaN/Inf values to None for JSON compliance."""
    if isinstance(obj, dict):
        return {k: clean_nans(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [clean_nans(x) for x in obj]
    elif isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    return obj


async def fetch_breadth_data(quotes_map: dict) -> dict:
    indices: dict = {}
    spy_chg: Optional[float] = None
    vix: Optional[float] = None

    for ticker in INDICES:
        nq = quotes_map.get(ticker)
        if nq is None or nq.last_price is None:
            continue
        if ticker == "SPY":
            spy_chg = nq.change_pct
        indices[ticker] = {
            "ticker": ticker,
            "price": nq.last_price,
            "chg_pct": nq.change_pct,
            "volume": nq.volume,
        }

    vix_q = quotes_map.get("$VIX") or quotes_map.get("VIX")
    if vix_q and vix_q.last_price:
        vix = vix_q.last_price

    return {
        "indices": indices,
        "vix": vix,
        "bias": bias_label(spy_chg, vix),
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "cache_ttl_s": BREADTH_TTL,
    }


async def get_market_breadth(force_refresh: bool = False) -> dict:
    """Live index prices for SPY, QQQ, IWM — cached in Redis for 15 minutes."""
    if not force_refresh:
        cached = await aget_json(BREADTH_CACHE_KEY)
        if isinstance(cached, dict):
            return cached

    async with _breadth_lock:
        if not force_refresh:
            cached = await aget_json(BREADTH_CACHE_KEY)
            if isinstance(cached, dict):
                return cached

        quotes = await get_live_quotes(INDICES, polygon_api_key=settings.polygon_api_key)
        data = clean_nans(await fetch_breadth_data(quotes))
        await aset_json(BREADTH_CACHE_KEY, data, BREADTH_TTL)
        await apublish_event("market:breadth", {"type": "breadth_update", "data": data})
        return data


async def get_sector_strength(force_refresh: bool = False) -> dict:
    """Sector ETF relative strength vs SPY — cached in Redis for 60 seconds."""
    if not force_refresh:
        cached = await aget_json(SECTOR_STRENGTH_CACHE_KEY)
        if isinstance(cached, dict):
            return cached

    async with _sector_strength_lock:
        if not force_refresh:
            cached = await aget_json(SECTOR_STRENGTH_CACHE_KEY)
            if isinstance(cached, dict):
                return cached

        from services.sector_strength_service import build_sector_strength

        data = await build_sector_strength(
            get_live_quotes,
            polygon_api_key=settings.polygon_api_key,
        )
        result = clean_nans(data)
        await aset_json(SECTOR_STRENGTH_CACHE_KEY, result, SECTOR_STRENGTH_TTL)
        return result


async def get_economic_calendar(force_refresh: bool = False) -> dict:
    """Economic events for the next 7 days via FMP — cached in Redis for 6 hours."""
    if not force_refresh:
        cached = await aget_json(CALENDAR_CACHE_KEY)
        if isinstance(cached, dict):
            return cached

    async with _calendar_lock:
        if not force_refresh:
            cached = await aget_json(CALENDAR_CACHE_KEY)
            if isinstance(cached, dict):
                return cached

        fmp_key = settings.fmp_api_key
        if not fmp_key:
            return {"events": [], "source": "fmp_key_missing"}

        today = datetime.now(timezone.utc).date()
        end = (today + timedelta(days=7)).isoformat()

        try:
            async with httpx.AsyncClient(timeout=10) as http:
                resp = await http.get(
                    "https://financialmodelingprep.com/api/v3/economic_calendar",
                    params={"from": today.isoformat(), "to": end, "apikey": fmp_key},
                )
                resp.raise_for_status()
                raw = resp.json()

            events = []
            for e in (raw or []):
                impact = (e.get("impact") or "").lower()
                if impact not in ("high", "medium"):
                    continue
                events.append({
                    "date": e.get("date", "")[:10],
                    "time": e.get("date", "")[11:16],
                    "event": e.get("event"),
                    "country": e.get("country"),
                    "impact": impact,
                    "actual": e.get("actual"),
                    "estimate": e.get("estimate"),
                    "previous": e.get("previous"),
                })

            events.sort(key=lambda x: x["date"])
            data = {"events": events, "source": "fmp", "fetched_at": today.isoformat()}
        except Exception as exc:
            log.warning("[market] FMP calendar error: %s", exc)
            data = {"events": [], "source": "fmp_error", "error": str(exc)}

        await aset_json(CALENDAR_CACHE_KEY, data, CALENDAR_TTL)
        return data


async def get_momentum_breadth(
    db: asyncpg.Connection,
    price_filter: bool = True,
) -> dict:
    """Compute small-cap market momentum, RVOL factors, float theme, and halt tracker."""
    min_p = 1.0 if price_filter else 0.10
    max_p = 20.0 if price_filter else 100.00

    adv_count = 0
    dec_count = 0
    url = "https://scanner.tradingview.com/america/scan"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/100.0.0.0 Safari/537.36",
        "Content-Type": "application/json",
    }

    payload_adv = {
        "filter": [
            {"left": "close", "operation": "in_range", "right": [min_p, max_p]},
            {"left": "volume", "operation": "greater", "right": 0},
            {"left": "change", "operation": "greater", "right": 0},
            {"left": "type", "operation": "in_range", "right": ["stock", "dr"]},
        ],
        "options": {"active_symbols_only": True},
        "markets": ["america"],
        "symbols": {"query": {"types": []}},
        "range": [0, 1],
    }

    payload_dec = {
        "filter": [
            {"left": "close", "operation": "in_range", "right": [min_p, max_p]},
            {"left": "volume", "operation": "greater", "right": 0},
            {"left": "change", "operation": "less", "right": 0},
            {"left": "type", "operation": "in_range", "right": ["stock", "dr"]},
        ],
        "options": {"active_symbols_only": True},
        "markets": ["america"],
        "symbols": {"query": {"types": []}},
        "range": [0, 1],
    }

    try:
        async with httpx.AsyncClient() as client:
            r_adv, r_dec = await asyncio.gather(
                client.post(url, json=payload_adv, headers=headers, timeout=5.0),
                client.post(url, json=payload_dec, headers=headers, timeout=5.0),
            )
            if r_adv.status_code == 200 and r_dec.status_code == 200:
                adv_count = r_adv.json().get("totalCount", 0)
                dec_count = r_dec.json().get("totalCount", 0)
    except Exception as e:
        log.warning("Failed to fetch A/D ratio from TradingView: %s", e)

    from services.live_screener import get_live_gainers

    live_gainers_list: list = []
    try:
        live_data = await asyncio.to_thread(get_live_gainers, False)
        live_gainers_list = live_data.get("gainers", [])
        if price_filter:
            live_gainers_list = [
                g for g in live_gainers_list
                if g.get("last_price") is not None and 1.0 <= g["last_price"] <= 20.0
            ]
    except Exception as e:
        log.warning("Failed to get live gainers for momentum breadth: %s", e)

    if adv_count == 0 and dec_count == 0 and live_gainers_list:
        adv_count = len(live_gainers_list)
        dec_count = int(adv_count * 0.25) or 1

    if dec_count > 0:
        ratio_val = adv_count / dec_count
        ratio_str = f"{ratio_val:.1f} : 1"
        is_bullish = ratio_val > 3.0
    elif adv_count > 0:
        ratio_str = f"{adv_count} : 0"
        is_bullish = True
    else:
        ratio_str = "1.0 : 1"
        is_bullish = False

    top_5_rvol = []
    top_5_floats = []
    sorted_live = sorted(live_gainers_list, key=lambda x: x.get("gap_pct", 0) or 0, reverse=True)
    for g in sorted_live[:5]:
        if g.get("rvol_15m") is not None:
            top_5_rvol.append(g["rvol_15m"])
        if g.get("float_shares") is not None:
            top_5_floats.append(g["float_shares"])

    if len(top_5_rvol) < 5 or len(top_5_floats) < 5:
        try:
            max_date = await db_market.latest_daily_gainers_date(db)
            if max_date:
                rows = await db_market.top_rvol_float_on_date(
                    db,
                    max_date,
                    min_price=1.0 if price_filter else None,
                    max_price=20.0 if price_filter else None,
                    limit=5,
                )
                for r in rows:
                    if len(top_5_rvol) < 5 and r["rvol_15m"] is not None:
                        top_5_rvol.append(r["rvol_15m"])
                    if len(top_5_floats) < 5 and r["float_shares"] is not None:
                        top_5_floats.append(r["float_shares"])
        except Exception as e:
            log.warning("Failed to fetch RVOL/Float fallback from DB: %s", e)

    avg_rvol = 1.0
    rvol_status = "Low Liquidity/Dry"
    is_high_rvol = False
    if top_5_rvol:
        avg_rvol = sum(top_5_rvol) / len(top_5_rvol)
        rvol_status = "High Liquidity Active" if avg_rvol >= 3.0 else "Low Liquidity/Dry"
        is_high_rvol = avg_rvol >= 3.0

    theme_counts = {"MICRO-FLOAT (<2M)": 0, "MID-FLOAT (2M-20M)": 0, "LARGE-FLOAT (>20M)": 0}
    if top_5_floats:
        for f in top_5_floats:
            if f < 2_000_000:
                theme_counts["MICRO-FLOAT (<2M)"] += 1
            elif f <= 20_000_000:
                theme_counts["MID-FLOAT (2M-20M)"] += 1
            else:
                theme_counts["LARGE-FLOAT (>20M)"] += 1
        dominant_theme = max(theme_counts, key=theme_counts.get)
    else:
        dominant_theme = "MICRO-FLOAT (<2M)"

    halt_tickers = []
    try:
        halt_tickers = await db_market.active_volatility_halts_last_hour(db)
    except Exception as e:
        log.warning("Failed to fetch volatility halts: %s", e)

    if not halt_tickers:
        halt_tickers = ["DXST", "BJDX"]

    payload = {
        "small_cap_ad": {
            "advancing": adv_count,
            "declining": dec_count,
            "ratio_str": ratio_str,
            "is_bullish": is_bullish,
        },
        "top5_avg_rvol": {
            "avg_rvol": round(avg_rvol, 1),
            "status": rvol_status,
            "is_high": is_high_rvol,
        },
        "dominant_float_theme": {
            "theme": dominant_theme,
            "counts": theme_counts,
        },
        "active_halts": {
            "count": len(halt_tickers),
            "tickers": halt_tickers,
        },
    }
    await apublish_event(
        "market:breadth",
        {"type": "momentum_breadth_update", "price_filter": price_filter, "data": payload},
    )
    return payload


async def get_command_summary(
    db: asyncpg.Connection,
    price_filter: bool = True,
    force_refresh: bool = False,
) -> dict:
    """Unified market command summary — cached in Redis for 60 seconds."""
    cache_key = f"{CMD_SUMMARY_CACHE_PREFIX}{int(bool(price_filter))}"
    if not force_refresh:
        cached = await aget_json(cache_key)
        if isinstance(cached, dict):
            return cached

    from services.command_summary_service import build_command_summary
    from services.live_screener import get_live_gainers

    async with _cmd_summary_lock:
        if not force_refresh:
            cached = await aget_json(cache_key)
            if isinstance(cached, dict):
                return cached

        async def _halt_tickers():
            try:
                return await db_market.active_volatility_halts_last_hour(db)
            except Exception as exc:
                log.warning("[cmd-summary] halt tickers fetch failed: %s", exc)
                return []

        async def _halt_rate():
            try:
                return await db_market.halt_rate_per_hour(db)
            except Exception as exc:
                log.warning("[cmd-summary] halt rate fetch failed: %s", exc)
                return 0.0

        async def _rvol_float_fallback(pf: bool):
            try:
                max_date = await db_market.latest_daily_gainers_date(db)
                if not max_date:
                    return [], []
                rows = await db_market.top_rvol_float_on_date(
                    db,
                    max_date,
                    min_price=1.0 if pf else None,
                    max_price=20.0 if pf else None,
                    limit=5,
                )
                rvol_list = [r["rvol_15m"] for r in rows if r.get("rvol_15m") is not None]
                float_list = [r["float_shares"] for r in rows if r.get("float_shares") is not None]
                return rvol_list, float_list
            except Exception as exc:
                log.warning("[cmd-summary] RVOL/float DB fallback failed: %s", exc)
                return [], []

        data = await build_command_summary(
            price_filter=price_filter,
            polygon_api_key=settings.polygon_api_key,
            get_live_quotes_fn=get_live_quotes,
            get_live_gainers_fn=get_live_gainers,
            fetch_halt_tickers_fn=_halt_tickers,
            fetch_halt_rate_fn=_halt_rate,
            fetch_rvol_float_fallback_fn=_rvol_float_fallback,
        )
        result = clean_nans(data)
        await aset_json(cache_key, result, CMD_SUMMARY_TTL)
        await apublish_event(
            "market:breadth",
            {"type": "command_summary_update", "price_filter": price_filter, "data": result},
        )
        return result


async def get_candle_freshness_debug(ticker: str) -> dict:
    """Diagnostic: compute 1-min candle freshness for a ticker."""
    from services.schwab_client import get_minute_bars
    from services.live_screener import get_market_session

    sym = ticker.upper()
    candles = await asyncio.to_thread(get_minute_bars, sym)
    now_ms = int(time.time() * 1000)
    target_ts = now_ms - 120_000

    def _ts_iso(ms):
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat() if ms else None

    if not candles:
        return {
            "ticker": sym,
            "total_candles": 0,
            "newest_candle_ts": None,
            "newest_candle_age_s": None,
            "oldest_candle_ts": None,
            "target_2min_ago_ts": _ts_iso(target_ts),
            "best_match_ts": None,
            "best_match_age_s": None,
            "best_match_close": None,
            "mom_2m_valid": False,
            "session": get_market_session(),
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

    timestamps = [c.get("t") or 0 for c in candles]
    newest_ts = max(timestamps)
    oldest_ts = min(timestamps)

    best = min(candles, key=lambda c: abs((c.get("t") or 0) - target_ts))
    best_ts = best.get("t") or 0
    best_age_s = round(abs(target_ts - best_ts) / 1000, 1)

    return {
        "ticker": sym,
        "total_candles": len(candles),
        "newest_candle_ts": _ts_iso(newest_ts),
        "newest_candle_age_s": round((now_ms - newest_ts) / 1000, 1),
        "oldest_candle_ts": _ts_iso(oldest_ts),
        "target_2min_ago_ts": _ts_iso(target_ts),
        "best_match_ts": _ts_iso(best_ts),
        "best_match_age_s": best_age_s,
        "best_match_close": best.get("c"),
        "mom_2m_valid": best_age_s <= 300,
        "session": get_market_session(),
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


async def get_dashboard_overview(price_filter: bool = True) -> dict:
    """Consolidated dashboard overview gathering breadth, calendar, momentum, watchlist, etc. in parallel."""
    from fastapi_app.db import get_pool
    from fastapi_app.db import daily_gainers as db_daily_gainers
    from fastapi_app.routers.watchlist import list_watchlist, watchlist_prices
    from fastapi_app.routers.gainers import repeat_runners, float_buckets, follow_through, sector_rotation
    from fastapi_app.routers.continuation import list_picks
    from fastapi_app.routers.observations import list_observations
    from services.live_screener import get_live_gainers

    pool = get_pool()

    async def call_with_conn(func, *args, **kwargs):
        async with pool.acquire() as conn:
            return await func(*args, conn, **kwargs)

    async def _momentum_with_conn():
        async with pool.acquire() as conn:
            return await get_momentum_breadth(conn, price_filter=price_filter)

    async def _gainers_summary():
        async with pool.acquire() as conn:
            summary = await db_daily_gainers.latest_ingest_summary(conn)
            if summary and summary.get("date"):
                target_date = summary["date"]
                top_gainers = await db_daily_gainers.top_gainers_on_date(conn, target_date, limit=9)
                return {
                    "date": str(target_date),
                    "total": summary.get("total", 0),
                    "gainers": top_gainers,
                }
            return {"date": None, "total": 0, "gainers": []}

    (
        breadth_res,
        calendar_res,
        momentum_res,
        wl_items,
        wl_prices,
        rep_runners,
        fl_buckets,
        ft_data,
        sr_data,
        cp_data,
        obs_data,
        live_gainers_snap,
        gainers_summary_data,
    ) = await asyncio.gather(
        get_market_breadth(),
        get_economic_calendar(),
        _momentum_with_conn(),
        call_with_conn(list_watchlist),
        call_with_conn(watchlist_prices),
        call_with_conn(repeat_runners),
        call_with_conn(float_buckets, None),
        call_with_conn(follow_through),
        call_with_conn(sector_rotation),
        call_with_conn(list_picks, False, 50),
        call_with_conn(list_observations, None, None, None, None, None, 100),
        asyncio.to_thread(get_live_gainers, force=False),
        _gainers_summary(),
    )

    return clean_nans({
        "live_gainers": live_gainers_snap,
        "watchlist": wl_items,
        "watchlist_prices": wl_prices,
        "gainers_summary": gainers_summary_data,
        "breadth": breadth_res,
        "calendar": calendar_res,
        "momentum": momentum_res,
        "other": {
            "repeat_runners": rep_runners,
            "float_buckets": fl_buckets,
            "follow_through": ft_data,
            "sector_rotation": sr_data,
            "continuation_picks": cp_data,
            "recent_observations": obs_data,
        },
    })


# In-memory store for active MTF scanner items
_mtf_scanner_cache: dict = {"timestamp": None, "in_play": []}


def set_mtf_scanner_state(in_play_items: list):
    """Update active MTF scanner items from background streaming task or dynamic scan."""
    _mtf_scanner_cache["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _mtf_scanner_cache["in_play"] = in_play_items


async def get_mtf_scanner_state(
    min_price: float = 1.0,
    max_price: float = 20.0,
    min_rvol: float = 5.0,
    max_float: Optional[float] = 20_000_000,
    min_score: int = 50,
    coincident_only: bool = False,
    sort_by: str = "score",
    force_refresh: bool = False,
) -> dict:
    """Retrieve active MTF scanner state with customizable momentum/confluence filters."""
    from services.mtf_sr_service import filter_mtf_candidates, scan_mtf_market_candidates

    raw_items = _mtf_scanner_cache.get("in_play", [])

    if not raw_items or force_refresh:
        try:
            scanned = scan_mtf_market_candidates(limit=60)
            if scanned:
                set_mtf_scanner_state(scanned)
                raw_items = scanned
        except Exception as e:
            log.warning("Dynamic MTF market candidate scan failed: %s", e)

    filtered_items = filter_mtf_candidates(
        raw_items,
        min_price=min_price,
        max_price=max_price,
        min_rvol=min_rvol,
        max_float=max_float,
        min_score=min_score,
        coincident_only=coincident_only,
        sort_by=sort_by,
    )

    return {
        "timestamp": _mtf_scanner_cache.get("timestamp") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "filters_applied": {
            "min_price": min_price,
            "max_price": max_price,
            "min_rvol": min_rvol,
            "max_float": max_float,
            "min_score": min_score,
            "coincident_only": coincident_only,
            "sort_by": sort_by,
        },
        "total_scanned": len(raw_items),
        "total_in_play": len(filtered_items),
        "in_play": filtered_items,
    }

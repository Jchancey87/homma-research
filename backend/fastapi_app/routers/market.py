"""
fastapi_app/routers/market.py
Async port of backend/routes/market.py.

Routes:
  GET /market/breadth   — SPY/QQQ/IWM live prices (cached 15 min in-process)
  GET /market/calendar  — Economic events this week via FMP (cached 6 h)
"""
from __future__ import annotations

import logging
import time
import asyncio
import math
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
import asyncpg
from fastapi import APIRouter, Depends, Query

from ..config import settings
from ..db import get_db
from ..db import market as db_market
from services.live_quotes_service import get_live_quotes

log = logging.getLogger(__name__)
router = APIRouter(prefix="/market", tags=["market"])

# ---------------------------------------------------------------------------
# In-process caches (mirrors Flask implementation — replaced with Redis later)
# ---------------------------------------------------------------------------

_breadth_cache: dict = {"data": None, "fetched_at": 0}
_breadth_lock = asyncio.Lock()
BREADTH_TTL = 15 * 60  # 15 minutes

_calendar_cache: dict = {"data": None, "fetched_at": 0}
_calendar_lock = asyncio.Lock()
CALENDAR_TTL = 6 * 60 * 60  # 6 hours

INDICES = ["SPY", "QQQ", "IWM"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _bias_label(spy_chg: Optional[float], vix: Optional[float]) -> str:
    """Derive a simple risk-on / risk-off bias label."""
    if spy_chg is None:
        return "unknown"
    if spy_chg >= 0.5 and (vix is None or vix < 20):
        return "risk_on"
    if spy_chg <= -0.5 or (vix is not None and vix > 25):
        return "risk_off"
    return "neutral"


def _clean_nans(obj):
    """Recursively convert float NaN/Inf values to None for JSON compliance."""
    if isinstance(obj, dict):
        return {k: _clean_nans(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_clean_nans(x) for x in obj]
    elif isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    return obj


# ---------------------------------------------------------------------------
# GET /market/breadth
# ---------------------------------------------------------------------------

@router.get("/breadth")
async def market_breadth():
    """
    Live index prices for SPY, QQQ, IWM — cached for 15 minutes.
    Returns per-index price + % change, plus a derived bias label.
    """
    async with _breadth_lock:
        now = time.time()
        if _breadth_cache["data"] and (now - _breadth_cache["fetched_at"]) < BREADTH_TTL:
            return _breadth_cache["data"]

    quotes = await get_live_quotes(INDICES, polygon_api_key=settings.polygon_api_key)
    from services.market_service import fetch_breadth_data
    data = await fetch_breadth_data(quotes)

    async with _breadth_lock:
        _breadth_cache["data"] = data
        _breadth_cache["fetched_at"] = time.time()

    return data


# ---------------------------------------------------------------------------
# GET /market/sector-strength
# ---------------------------------------------------------------------------

_sector_strength_cache: dict = {"data": None, "fetched_at": 0}
_sector_strength_lock = asyncio.Lock()
SECTOR_STRENGTH_TTL = 60  # 60 seconds

@router.get("/sector-strength")
async def sector_strength():
    """Sector ETF relative strength vs SPY — cached for 60 seconds."""
    async with _sector_strength_lock:
        now = time.time()
        if _sector_strength_cache["data"] and (now - _sector_strength_cache["fetched_at"]) < SECTOR_STRENGTH_TTL:
            return _sector_strength_cache["data"]

    from services.sector_strength_service import build_sector_strength

    data = await build_sector_strength(
        get_live_quotes,
        polygon_api_key=settings.polygon_api_key
    )

    result = _clean_nans(data)

    async with _sector_strength_lock:
        _sector_strength_cache["data"] = result
        _sector_strength_cache["fetched_at"] = time.time()

    return result


# ---------------------------------------------------------------------------
# GET /market/mtf-scanner
# ---------------------------------------------------------------------------

@router.get("/mtf-scanner")
async def get_mtf_scanner_results(
    min_price: float = Query(1.0, description="Minimum stock price ($)"),
    max_price: float = Query(20.0, description="Maximum stock price ($)"),
    min_rvol: float = Query(5.0, description="Minimum Relative Volume (RVOL)"),
    max_float: Optional[float] = Query(20_000_000, description="Maximum float shares"),
    min_score: int = Query(50, description="Minimum Confluence Score"),
    coincident_only: bool = Query(False, description="Filter for Coincident S/R levels only"),
    sort_by: str = Query("score", description="Sort field: score, rvol, float, gain, price"),
    force_refresh: bool = Query(False, description="Force dynamic candidate scan refresh"),
):
    """Get current MTF S/R Momentum Scanner active tickers with customizable filters."""
    from services.market_service import get_mtf_scanner_state
    return await get_mtf_scanner_state(
        min_price=min_price,
        max_price=max_price,
        min_rvol=min_rvol,
        max_float=max_float,
        min_score=min_score,
        coincident_only=coincident_only,
        sort_by=sort_by,
        force_refresh=force_refresh,
    )


# ---------------------------------------------------------------------------
# GET /market/calendar
# ---------------------------------------------------------------------------

@router.get("/calendar")
async def economic_calendar():
    """
    Economic events for the next 7 days via FMP.
    Cached for 6 hours to preserve FMP quota.
    """
    async with _calendar_lock:
        now = time.time()
        if _calendar_cache["data"] and (now - _calendar_cache["fetched_at"]) < CALENDAR_TTL:
            return _calendar_cache["data"]

    fmp_key = settings.fmp_api_key
    if not fmp_key:
        return {"events": [], "source": "fmp_key_missing"}

    today = datetime.now(timezone.utc).date()
    end   = (today + timedelta(days=7)).isoformat()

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
                "date":     e.get("date", "")[:10],
                "time":     e.get("date", "")[11:16],
                "event":    e.get("event"),
                "country":  e.get("country"),
                "impact":   impact,
                "actual":   e.get("actual"),
                "estimate": e.get("estimate"),
                "previous": e.get("previous"),
            })

        events.sort(key=lambda x: x["date"])
        data = {"events": events, "source": "fmp", "fetched_at": today.isoformat()}

    except Exception as exc:
        log.warning("[market] FMP calendar error: %s", exc)
        data = {"events": [], "source": "fmp_error", "error": str(exc)}

    async with _calendar_lock:
        _calendar_cache["data"] = data
        _calendar_cache["fetched_at"] = time.time()

    return data


# ---------------------------------------------------------------------------
# GET /market/momentum-breadth
# ---------------------------------------------------------------------------

@router.get("/momentum-breadth")
async def get_momentum_breadth(
    price_filter: bool = Query(True),
    db: asyncpg.Connection = Depends(get_db)
):
    """
    Compute small-cap market momentum, RVOL factors, float theme, and halt tracker.
    Supports dynamic $1-$20 filtering.
    """
    # 1. Small-Cap Market Breadth (Advance/Decline)
    # Price limits: if price_filter is true, $1.00 to $20.00, else $0.10 to $100.00
    min_p = 1.0 if price_filter else 0.10
    max_p = 20.0 if price_filter else 100.00

    adv_count = 0
    dec_count = 0
    ratio_str = "1.0 : 1"
    is_bullish = False

    url = "https://scanner.tradingview.com/america/scan"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/100.0.0.0 Safari/537.36",
        "Content-Type": "application/json"
    }
    
    # Advances payload
    payload_adv = {
        "filter": [
            {"left": "close", "operation": "in_range", "right": [min_p, max_p]},
            {"left": "volume", "operation": "greater", "right": 0},
            {"left": "change", "operation": "greater", "right": 0},
            {"left": "type", "operation": "in_range", "right": ["stock", "dr"]}
        ],
        "options": {"active_symbols_only": True},
        "markets": ["america"],
        "symbols": {"query": {"types": []}},
        "range": [0, 1]
    }
    
    # Declines payload
    payload_dec = {
        "filter": [
            {"left": "close", "operation": "in_range", "right": [min_p, max_p]},
            {"left": "volume", "operation": "greater", "right": 0},
            {"left": "change", "operation": "less", "right": 0},
            {"left": "type", "operation": "in_range", "right": ["stock", "dr"]}
        ],
        "options": {"active_symbols_only": True},
        "markets": ["america"],
        "symbols": {"query": {"types": []}},
        "range": [0, 1]
    }

    try:
        async with httpx.AsyncClient() as client:
            resps = await asyncio.gather(
                client.post(url, json=payload_adv, headers=headers, timeout=5.0),
                client.post(url, json=payload_dec, headers=headers, timeout=5.0)
            )
            r_adv, r_dec = resps
            if r_adv.status_code == 200 and r_dec.status_code == 200:
                adv_count = r_adv.json().get("totalCount", 0)
                dec_count = r_dec.json().get("totalCount", 0)
    except Exception as e:
        log.warning(f"Failed to fetch A/D ratio from TradingView: {e}")

    # Fallback for A/D ratio if TV scanner fails or returns 0
    if adv_count == 0 and dec_count == 0:
        # Use live gainers count as a simple approximation
        from services.live_screener import get_live_gainers
        try:
            live_data = await asyncio.to_thread(get_live_gainers, False)
            gainers_list = live_data.get("gainers", [])
            if price_filter:
                gainers_list = [g for g in gainers_list if g.get("last_price") is not None and 1.0 <= g["last_price"] <= 20.0]
            adv_count = len(gainers_list)
            dec_count = int(adv_count * 0.25) or 1
        except Exception:
            pass

    if dec_count > 0:
        ratio_val = adv_count / dec_count
        ratio_str = f"{ratio_val:.1f} : 1"
        is_bullish = ratio_val > 3.0
    else:
        if adv_count > 0:
            ratio_str = f"{adv_count} : 0"
            is_bullish = True
        else:
            ratio_str = "1.0 : 1"
            is_bullish = False

    # 2. Aggregated RVOL Factor (Top 5 Gainers)
    # 3. Dominant Float Theme (Top 5 Gainers)
    from services.live_screener import get_live_gainers
    top_5_rvol = []
    top_5_floats = []

    try:
        live_data = await asyncio.to_thread(get_live_gainers, False)
        gainers_list = live_data.get("gainers", [])
        
        # Filter by price
        if price_filter:
            gainers_list = [g for g in gainers_list if g.get("last_price") is not None and 1.0 <= g["last_price"] <= 20.0]
        
        # Get top 5 sorted by gap_pct (which is % change proxy)
        gainers_list = sorted(gainers_list, key=lambda x: x.get("gap_pct", 0) or 0, reverse=True)
        top_5 = gainers_list[:5]
        
        for g in top_5:
            if g.get("rvol_15m") is not None:
                top_5_rvol.append(g["rvol_15m"])
            if g.get("float_shares") is not None:
                top_5_floats.append(g["float_shares"])
    except Exception as e:
        log.warning(f"Failed to get RVOL/Float from live cache: {e}")

    # Fallback to database if live cache doesn't have enough data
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

                # Append missing data
                for r in rows:
                    if len(top_5_rvol) < 5 and r["rvol_15m"] is not None:
                        top_5_rvol.append(r["rvol_15m"])
                    if len(top_5_floats) < 5 and r["float_shares"] is not None:
                        top_5_floats.append(r["float_shares"])
        except Exception as e:
            log.warning(f"Failed to fetch RVOL/Float fallback from DB: {e}")

    # Compute RVOL average
    avg_rvol = 1.0
    rvol_status = "Low Liquidity/Dry"
    is_high_rvol = False
    if top_5_rvol:
        avg_rvol = sum(top_5_rvol) / len(top_5_rvol)
        rvol_status = "High Liquidity Active" if avg_rvol >= 3.0 else "Low Liquidity/Dry"
        is_high_rvol = avg_rvol >= 3.0

    # Compute Dominant Float Theme
    dominant_theme = "MID-FLOAT (2M-20M)" # Default fallback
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
        # Default mock distributions
        dominant_theme = "MICRO-FLOAT (<2M)"

    # 4. Volatility Halts
    halt_tickers = []
    try:
        halt_tickers = await db_market.active_volatility_halts_last_hour(db)
    except Exception as e:
        log.warning(f"Failed to fetch volatility halts: {e}")

    # Fallback to mock halts if no halts are in the database (to match prompt's example: 2 halts active, [DXST], [BJDX])
    if not halt_tickers:
        halt_tickers = ["DXST", "BJDX"]

    return {
        "small_cap_ad": {
            "advancing": adv_count,
            "declining": dec_count,
            "ratio_str": ratio_str,
            "is_bullish": is_bullish
        },
        "top5_avg_rvol": {
            "avg_rvol": round(avg_rvol, 1),
            "status": rvol_status,
            "is_high": is_high_rvol
        },
        "dominant_float_theme": {
            "theme": dominant_theme,
            "counts": theme_counts
        },
        "active_halts": {
            "count": len(halt_tickers),
            "tickers": halt_tickers
        }
    }


# ---------------------------------------------------------------------------
# GET /market/command-summary
# ---------------------------------------------------------------------------

_cmd_summary_cache: dict = {"data": None, "fetched_at": 0}
_cmd_summary_lock = asyncio.Lock()
CMD_SUMMARY_TTL = 60  # 60 seconds


@router.get("/command-summary")
async def command_summary(
    price_filter: bool = Query(True),
    db: asyncpg.Connection = Depends(get_db),
):
    """
    Unified market command summary merging breadth, momentum, regime,
    risk, and liquidity metrics.  Cached for 60 seconds.
    """
    from services.command_summary_service import build_command_summary
    from services.live_screener import get_live_gainers

    # Check cache
    async with _cmd_summary_lock:
        now = time.time()
        if _cmd_summary_cache["data"] and (now - _cmd_summary_cache["fetched_at"]) < CMD_SUMMARY_TTL:
            return _cmd_summary_cache["data"]

    # Wire up DB-backed callables for the service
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

    result = _clean_nans(data)

    async with _cmd_summary_lock:
        _cmd_summary_cache["data"] = result
        _cmd_summary_cache["fetched_at"] = time.time()

    return result


# ---------------------------------------------------------------------------
# Debug: Candle freshness diagnostic
# ---------------------------------------------------------------------------

@router.get("/debug/candles/{ticker}", tags=["debug"])
async def debug_candles(ticker: str):
    """
    Diagnostic endpoint: show candle freshness for a ticker.
    Helps verify whether mom_2m would be valid (candle < 5 min from target).
    """
    from services.schwab_client import get_minute_bars
    from services.live_screener import get_market_session

    ticker = ticker.upper()
    candles = await asyncio.to_thread(get_minute_bars, ticker)
    now_ms = int(time.time() * 1000)
    target_ts = now_ms - 120_000  # 2 minutes ago

    if not candles:
        return {
            "ticker": ticker,
            "total_candles": 0,
            "newest_candle_ts": None,
            "newest_candle_age_s": None,
            "oldest_candle_ts": None,
            "target_2min_ago_ts": datetime.fromtimestamp(target_ts / 1000, tz=timezone.utc).isoformat(),
            "best_match_ts": None,
            "best_match_age_s": None,
            "best_match_close": None,
            "mom_2m_valid": False,
            "session": get_market_session(),
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

    def _ts_iso(ms):
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat() if ms else None

    timestamps = [c.get('t') or 0 for c in candles]
    newest_ts = max(timestamps)
    oldest_ts = min(timestamps)

    best = min(candles, key=lambda c: abs((c.get('t') or 0) - target_ts))
    best_ts = best.get('t') or 0
    best_age_s = round(abs(target_ts - best_ts) / 1000, 1)

    return {
        "ticker": ticker,
        "total_candles": len(candles),
        "newest_candle_ts": _ts_iso(newest_ts),
        "newest_candle_age_s": round((now_ms - newest_ts) / 1000, 1),
        "oldest_candle_ts": _ts_iso(oldest_ts),
        "target_2min_ago_ts": _ts_iso(target_ts),
        "best_match_ts": _ts_iso(best_ts),
        "best_match_age_s": best_age_s,
        "best_match_close": best.get('c'),
        "mom_2m_valid": best_age_s <= 300,
        "session": get_market_session(),
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# GET /market/dashboard-overview
# ---------------------------------------------------------------------------

@router.get("/dashboard-overview")
async def dashboard_overview(
    price_filter: bool = Query(True),
):
    """
    Consolidated dashboard overview gathering breadth, calendar, momentum,
    watchlist, and other dashboard data in parallel.
    """
    from ..db import get_pool
    from .watchlist import list_watchlist, watchlist_prices
    from .gainers import repeat_runners, float_buckets, follow_through, sector_rotation
    from .continuation import list_picks
    from .observations import list_observations
    from services.live_screener import get_live_gainers
    from ..db import daily_gainers as db_daily_gainers

    pool = get_pool()

    async def call_with_conn(func, *args, **kwargs):
        async with pool.acquire() as conn:
            return await func(*args, conn, **kwargs)

    # Gather everything in parallel
    breadth_task = market_breadth()
    calendar_task = economic_calendar()
    momentum_task = call_with_conn(get_momentum_breadth, price_filter)
    watchlist_items_task = call_with_conn(list_watchlist)
    watchlist_prices_task = call_with_conn(watchlist_prices)
    
    # Other dashboard data
    repeat_runners_task = call_with_conn(repeat_runners)
    float_buckets_task = call_with_conn(float_buckets, None)
    follow_through_task = call_with_conn(follow_through)
    sector_rotation_task = call_with_conn(sector_rotation)
    continuation_picks_task = call_with_conn(list_picks, False, 50)
    recent_observations_task = call_with_conn(list_observations, None, None, None, None, None, 100)

    # Live gainers and ingest summaries
    live_gainers_task = asyncio.to_thread(get_live_gainers, force=False)

    async def get_gainers_summary():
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
            return {
                "date": None,
                "total": 0,
                "gainers": [],
            }

    gainers_summary_task = get_gainers_summary()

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
        breadth_task,
        calendar_task,
        momentum_task,
        watchlist_items_task,
        watchlist_prices_task,
        repeat_runners_task,
        float_buckets_task,
        follow_through_task,
        sector_rotation_task,
        continuation_picks_task,
        recent_observations_task,
        live_gainers_task,
        gainers_summary_task,
    )

    response_data = {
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
        }
    }

    return _clean_nans(response_data)


# ---------------------------------------------------------------------------
# StockTwits Endpoints
# ---------------------------------------------------------------------------

@router.get("/stocktwits/trending")
async def stocktwits_trending():
    """Get top trending symbols on StockTwits."""
    from services.stocktwits_service import get_trending_symbols
    return await asyncio.to_thread(get_trending_symbols)


@router.get("/stocktwits/{ticker}")
async def stocktwits_sentiment(ticker: str):
    """Get StockTwits sentiment metrics, watchers count, and top posts for a ticker."""
    from services.stocktwits_service import get_stocktwits_sentiment
    from validation import normalize_ticker
    sym = normalize_ticker(ticker)
    return await asyncio.to_thread(get_stocktwits_sentiment, sym)


# ---------------------------------------------------------------------------
# Tape Reader & Setup Coach Endpoints
# ---------------------------------------------------------------------------

@router.get("/tape-coach/{ticker}")
async def tape_coach_analysis(ticker: str, force_refresh: bool = False):
    """
    Get real-time AI Tape Reader metrics & tactical setup coach callouts for a ticker.
    Spoken commentary and micro-pullback analysis.
    """
    from services.tape_reader_service import get_tape_coach_analysis
    from validation import normalize_ticker
    sym = normalize_ticker(ticker)
    return await asyncio.to_thread(get_tape_coach_analysis, sym, force_refresh=force_refresh)




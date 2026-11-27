"""
fastapi_app/routers/market.py
Thin RFC-001 router delegating all market intelligence, Redis caching,
external API calls, and analytics to `services/market_service.py`,
`services/stocktwits_service.py`, and `services/tape_reader_service.py`.
"""
from __future__ import annotations

import asyncio
from typing import Optional

import asyncpg
from fastapi import APIRouter, Depends, Query, Request

from ..db import get_db
from ..rate_limit import enforce_llm_rate_limit
from services import market_service
from validation import normalize_ticker

router = APIRouter(prefix="/market", tags=["market"])


@router.get("/breadth")
async def market_breadth():
    """Live index prices for SPY, QQQ, IWM — cached in Redis for 15 minutes."""
    return await market_service.get_market_breadth()


@router.get("/sector-strength")
async def sector_strength():
    """Sector ETF relative strength vs SPY — cached in Redis for 60 seconds."""
    return await market_service.get_sector_strength()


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
    return await market_service.get_mtf_scanner_state(
        min_price=min_price,
        max_price=max_price,
        min_rvol=min_rvol,
        max_float=max_float,
        min_score=min_score,
        coincident_only=coincident_only,
        sort_by=sort_by,
        force_refresh=force_refresh,
    )


@router.get("/calendar")
async def economic_calendar():
    """Economic events for the next 7 days via FMP — cached in Redis for 6 hours."""
    return await market_service.get_economic_calendar()


@router.get("/momentum-breadth")
async def get_momentum_breadth(
    price_filter: bool = Query(True),
    db: asyncpg.Connection = Depends(get_db),
):
    """Compute small-cap market momentum, RVOL factors, float theme, and halt tracker."""
    return await market_service.get_momentum_breadth(db, price_filter=price_filter)


@router.get("/command-summary")
async def command_summary(
    price_filter: bool = Query(True),
    db: asyncpg.Connection = Depends(get_db),
):
    """Unified market command summary — cached in Redis for 60 seconds."""
    return await market_service.get_command_summary(db, price_filter=price_filter)


@router.get("/debug/candles/{ticker}", tags=["debug"])
async def debug_candles(ticker: str):
    """Diagnostic endpoint: show 1-minute candle freshness for a ticker."""
    return await market_service.get_candle_freshness_debug(ticker)


@router.get("/dashboard-overview")
async def dashboard_overview(price_filter: bool = Query(True)):
    """Consolidated dashboard overview gathering breadth, calendar, momentum, and watchlist in parallel."""
    return await market_service.get_dashboard_overview(price_filter=price_filter)


@router.get("/stocktwits/trending")
async def stocktwits_trending():
    """Get top trending symbols on StockTwits."""
    from services.stocktwits_service import get_trending_symbols
    return await asyncio.to_thread(get_trending_symbols)


@router.get("/stocktwits/{ticker}")
async def stocktwits_sentiment(ticker: str):
    """Get StockTwits sentiment metrics, watchers count, and top posts for a ticker."""
    from services.stocktwits_service import get_stocktwits_sentiment
    return await asyncio.to_thread(get_stocktwits_sentiment, normalize_ticker(ticker))


@router.get("/tape-coach/{ticker}")
async def tape_coach_analysis(ticker: str, request: Request, force_refresh: bool = False):
    """Get real-time AI Tape Reader metrics & tactical setup coach callouts for a ticker."""
    from services.tape_reader_service import get_tape_coach_analysis
    sym = normalize_ticker(ticker)
    enforce_llm_rate_limit(request, "tape_coach", ticker=sym, force=force_refresh)
    return await asyncio.to_thread(get_tape_coach_analysis, sym, force_refresh=force_refresh)

import os
import sys
import asyncio
import logging
import json
import time
from datetime import datetime, timedelta, timezone
import pytz
import redis
import asyncpg
import httpx
from collections import defaultdict
import uuid

# Try loading environment variables from backend/.env first (authoritative), then fallback to root .env
try:
    from dotenv import load_dotenv
    _backend_env_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../backend/.env"))
    if os.path.exists(_backend_env_path):
        load_dotenv(_backend_env_path)
    load_dotenv()
except ImportError:
    pass

from momentum_screener.schwab.auth import get_client
from typing import TypedDict
from schwab.streaming import StreamClient
from backend.services.alert_detection_service import (
    QuoteTick,
    SymbolState,
    evaluate_alerts,
)

logger = logging.getLogger(__name__)


# ── Kill switch ────────────────────────────────────────────────────────────
# Set True to disable all alert dispatch (Redis broadcast + Telegram).
# DB persistence is still written so history is preserved.
# Flip to False to re-enable when the new TradeStation import system is ready.
ALERTS_DISABLED: bool = os.getenv("ALERTS_DISABLED", "true").strip().lower() in ("1", "true", "yes")

# Decoupled database and configuration defaults from backend
ALERT_MIN_PCT_INCREASE = float(os.getenv("ALERT_MIN_PCT_INCREASE", "0.03"))
DATABASE_URL = os.getenv("DATABASE_URL", "")
ALERT_MIN_TIME_COOLDOWN_MINS = int(os.getenv("ALERT_MIN_TIME_COOLDOWN_MINUTES", "2"))

# Parse Redis URL
redis_url = os.getenv('CELERY_BROKER_URL', 'redis://localhost:6379/0')
# Create redis connection pool
redis_client = redis.Redis.from_url(redis_url)

# Time-of-day volume profile: multipliers for expected volume relative to 10d avg
# Keys are hour boundaries (ET): before 8am, 8-9am, 9-9:30am, 9:30-10am, 10-11am, 11am-2pm, 2-4pm, after 4pm
VOLUME_TOD_PROFILE = {
    'pre_8am': 0.02,
    '8am_9am': 0.08,
    '9am_930am': 0.15,    # pre-market active
    '930am_10am': 0.20,   # opening rush
    '10am_11am': 0.16,
    '11am_2pm': 0.14,
    '2pm_4pm': 0.18,      # afternoon ramp
    'post_4pm': 0.03,
}

STRATEGY_LABELS = {
    "NEAR_HOD_RADAR": "Near HOD Radar",
    "VOLUME_SPIKE": "Volume Spike",
    "PREV_DAY_BREAKOUT": "Prev Day High Breakout",
    "VWAP_CROSSOVER": "VWAP Crossover",
    "VWAP_BOUNCE": "VWAP Bounce",
    "RUNNING_UP": "Running Up",
    "BULL_FLAG": "Bull Flag",
    "MULTI_TF_CONFLUENCE": "Multi-TF Confluence",
    "HALT_RESUME_MOMENTUM": "Halt Resume Momentum",
    "VOLATILITY_HALT": "Volatility Halt",
    "VOLATILITY_RESUME": "Volatility Resume"
}

# Decoupled Celery app for task dispatch without backend dependencies
try:
    from celery import Celery
    celery_app = Celery("homma_screener_tasks", broker=redis_url)
except ImportError:
    class DummyCelery:
        def send_task(self, name, args=None, kwargs=None, **other_kwargs):
            logger.warning(f"Celery not installed. Task {name} dispatch skipped. Args: {args}")
    celery_app = DummyCelery()

class FundamentalsEntry(TypedDict, total=False):
    shares_outstanding: int
    market_cap: int
    pe_ratio: float
    dividend_yield: float
    vol_10d_avg: int
    high_52wk: float
    low_52wk: float
    float_category: str
    short_int_float: float
    yesterday_high: float
    yesterday_close: float

class SchwabStreamer:
    """
    Stateful Schwab Level 1 WebSocket Streamer Daemon.
    Handles dynamic subscription pooling, real-time technical indicators (VWAP, HOD),
    momentum filter evaluation, database logging, and Redis Pub/Sub broadcasting.
    """
    def __init__(self):
        self.client = get_client()
        self.stream_client = StreamClient(self.client)
        self.db_pool = None
        self.subscribed_symbols = set()
        
        # In-memory states
        self.fundamentals_cache: dict[str, FundamentalsEntry] = {}  # symbol -> dict
        self.vwap_state = {}          # symbol -> {'cum_vp': float, 'cum_vol': int, 'last_price': float, 'last_total_vol': int}
        self.price_history_1m = {}    # symbol -> list of float prices (rolling 1m window)
        self.completed_bars_1m = {}   # symbol -> list of dict of completed 1m candles
        self.bars_1m = {}             # symbol -> current 1m candle dict
        self.last_known_price = {}    # symbol -> last known price
        self.last_known_volume = {}   # symbol -> last known volume
        self.last_known_high = {}     # symbol -> last known high price
        self.last_known_low = {}      # symbol -> last known low price
        self.last_known_open = {}     # symbol -> last known open price
        self.last_known_bid = {}      # symbol -> last known bid price
        self.last_known_ask = {}      # symbol -> last known ask price
        self.prev_day_breakout_fired = set()  # set of symbols that fired breakout today
        self.current_date = None      # tracking current ET date
        self.cooldowns = {}           # symbol -> datetime of last alert
        self.halted_tickers = {}      # symbol -> timestamp of last halt alert
        self.halt_resume_times = {}   # symbol -> timestamp of last volatility resume (for post-halt suppression)
        self.watchlist_symbols = set()
        self.watchlist_tags = {}
        self.catalyst_tags = {}
        self.last_hod_breakout_time = {}
        self.prev_session_high = {}
        self.global_config = None
        self.configs = None
        self.config_service = "placeholder"
        self.fired_alerts_session = defaultdict(list)
        self.ticker_group_ids = {}
        self.mtf_sr_cache = {}          # symbol -> dict of computed S/R levels
        self.mtf_in_play_active = []    # list of active MTF_IN_PLAY dicts


        
    def _volume_tod_multiplier(self, now_et=None):
        """Return time-of-day volume multiplier for RVOL baseline calculation.
        Uses VOLUME_TOD_PROFILE to determine expected volume fraction at current time.
        """
        if now_et is None:
            now_et = datetime.now(pytz.timezone('America/New_York'))
        h, m = now_et.hour, now_et.minute
        if h < 8:
            return VOLUME_TOD_PROFILE['pre_8am']
        elif h < 9:
            return VOLUME_TOD_PROFILE['8am_9am']
        elif h == 9 and m < 30:
            return VOLUME_TOD_PROFILE['9am_930am']
        elif h == 9 or (h == 10 and m == 0):
            return VOLUME_TOD_PROFILE['930am_10am']
        elif h < 11:
            return VOLUME_TOD_PROFILE['10am_11am']
        elif h < 14:
            return VOLUME_TOD_PROFILE['11am_2pm']
        elif h < 16:
            return VOLUME_TOD_PROFILE['2pm_4pm']
        else:
            return VOLUME_TOD_PROFILE['post_4pm']

    def _get_cumulative_volume_fraction(self, now_et=None) -> float:
        """Calculate exact expected cumulative volume fraction at current ET time based on the intraday U-curve volume profile.
        Prevents initial open 1-minute volume spike distortion by replacing naive linear elapsed time division with piecewise cumulative curve.
        """
        if now_et is None:
            now_et = datetime.now(pytz.timezone('America/New_York'))
        h, m = now_et.hour, now_et.minute
        
        # Pre-market (4:00 AM - 9:30 AM ET)
        if h < 8:
            return 0.02
        elif h < 9:
            return 0.05 + ((m / 60.0) * 0.03)
        elif h == 9 and m < 30:
            return 0.08 + ((m / 30.0) * 0.07)
            
        # Regular Market Hours (9:30 AM - 4:00 PM ET)
        if h < 16:
            mins = (h - 9) * 60 + m - 30
            if mins <= 0:
                return 0.05
            elif mins <= 30:   # 9:30 - 10:00 AM (Opening Rush ~20%)
                frac = 0.05 + (mins / 30.0) * 0.20
            elif mins <= 60:   # 10:00 - 10:30 AM (~13%)
                frac = 0.25 + ((mins - 30) / 30.0) * 0.13
            elif mins <= 90:   # 10:30 - 11:00 AM (~9%)
                frac = 0.38 + ((mins - 60) / 30.0) * 0.09
            elif mins <= 150:  # 11:00 AM - 12:00 PM (~12%)
                frac = 0.47 + ((mins - 90) / 60.0) * 0.12
            elif mins <= 210:  # 12:00 PM - 1:00 PM (~8%)
                frac = 0.59 + ((mins - 150) / 60.0) * 0.08
            elif mins <= 270:  # 1:00 PM - 2:00 PM (~8%)
                frac = 0.67 + ((mins - 210) / 60.0) * 0.08
            elif mins <= 330:  # 2:00 PM - 3:00 PM (~10%)
                frac = 0.75 + ((mins - 270) / 60.0) * 0.10
            else:              # 3:00 PM - 4:00 PM (Power Hour ~15%)
                frac = 0.85 + ((mins - 330) / 60.0) * 0.15
            return max(0.01, min(1.0, frac))
            
        # Post-market (4:00 PM ET onwards)
        return 1.0

    def _volume_spike_threshold(self, now_et=None):
        """Dynamic VOLUME_SPIKE multiplier: tighter during high-volume periods, looser in low-volume windows."""
        if now_et is None:
            now_et = datetime.now(pytz.timezone('America/New_York'))
        h, m = now_et.hour, now_et.minute
        # Pre-market (4:00-9:00 AM): 7x (sparse, need stronger confirmation)
        if h < 9:
            return 7.0
        # Opening hour: 4x (lower bar, volume naturally surges)
        elif h == 9:
            return 4.0
        # Mid-morning 10-11am: 5x (normal)
        elif h < 11:
            return 5.0
        # Lunch 11am-2pm: 6x (quieter, need stronger signal)
        elif h < 14:
            return 6.0
        # Afternoon 2-4pm: 5x
        elif h < 16:
            return 5.0
        # Post-market: 7x (sparse, need stronger confirmation)
        else:
            return 7.0

    async def init_db(self):
        from urllib.parse import parse_qs, urlparse, urlsplit, urlunsplit

        raw_dsn = os.getenv('DATABASE_URL', DATABASE_URL)
        # Derive asyncpg ssl kwarg from DB_SSL_MODE or ?sslmode= before stripping query params
        override = os.getenv("DB_SSL_MODE", "").strip().lower()
        if override:
            mode = override
        else:
            qs = parse_qs(urlparse(raw_dsn).query)
            mode = (qs.get("sslmode", ["prefer"])[0] or "prefer").strip().lower()
        if mode in ("disable", "false", "0", "off"):
            ssl_arg = False
        elif mode in ("allow", "prefer", "require", "verify-ca", "verify-full"):
            ssl_arg = mode
        else:
            ssl_arg = "prefer"

        dsn = raw_dsn
        # Convert postgresql:// to postgres:// for asyncpg if necessary
        if dsn.startswith("postgresql://"):
            dsn = dsn.replace("postgresql://", "postgres://", 1)
        # Remove query parameters from DSN for asyncpg compatibility
        if "?" in dsn:
            dsn = dsn.split("?")[0]

        parts = urlsplit(dsn)
        if parts.password:
            host = parts.hostname or ""
            port = f":{parts.port}" if parts.port else ""
            user = parts.username or ""
            redacted = urlunsplit((parts.scheme, f"{user}:***@{host}{port}", parts.path, parts.query, parts.fragment))
        else:
            redacted = dsn

        logger.info("Connecting to database via asyncpg: %s (ssl=%s)", redacted, ssl_arg)
        self.db_pool = await asyncpg.create_pool(
            dsn=dsn,
            ssl=ssl_arg,
            min_size=1,
            max_size=5
        )
        from services.alert_config_service import AlertConfigService
        self.config_service = AlertConfigService(self.db_pool)
        logger.info("Database pool established.")

    async def load_fundamentals(self, symbols):
        """Load fundamentals and technical indicators from Postgres to memory cache.
        If missing from DB, fetches from Schwab API on-the-fly and saves to DB.
        """
        if not symbols:
            return
        
        async with self.db_pool.acquire() as conn:
            today_et = datetime.now(pytz.timezone('US/Eastern')).date()
            daily_rows = await conn.fetch("""
                SELECT symbol, high, close
                FROM (
                    SELECT symbol, date, high, close,
                           ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) as rn
                    FROM price_history_daily
                    WHERE symbol = ANY($1) AND date < $2
                ) t
                WHERE rn = 1
            """, list(symbols), today_et)
            yesterday_highs = {r['symbol']: r['high'] for r in daily_rows}
            yesterday_closes = {r['symbol']: r['close'] for r in daily_rows}

            rows = await conn.fetch("""
                SELECT symbol, shares_outstanding, market_cap, pe_ratio, dividend_yield,
                       vol_10d_avg, high_52wk, low_52wk, float_category, short_int_float
                FROM stock_fundamentals
                WHERE symbol = ANY($1)
            """, list(symbols))
            
            for r in rows:
                sym = r['symbol']
                self.fundamentals_cache[sym] = {
                    'shares_outstanding': r['shares_outstanding'] or 0,
                    'market_cap': r['market_cap'] or 0,
                    'pe_ratio': r['pe_ratio'] or 0.0,
                    'dividend_yield': r['dividend_yield'] or 0.0,
                    'vol_10d_avg': r['vol_10d_avg'] or 1,
                    'high_52wk': r['high_52wk'] or 0.0,
                    'low_52wk': r['low_52wk'] or 0.0,
                    'float_category': r['float_category'] or 'Unknown',
                    'short_int_float': r['short_int_float'] or 0.0,
                    'yesterday_high': yesterday_highs.get(sym, 0.0),
                    'yesterday_close': yesterday_closes.get(sym, 0.0)
                }

        # Identify missing symbols and fetch them from Schwab API on-the-fly
        missing = set(symbols) - set(self.fundamentals_cache.keys())
        if missing:
            logger.info(f"Fundamentals missing for {len(missing)} symbols: {missing}. Fetching from Schwab API...")
            from momentum_screener.schwab.http_client import get_instruments
            missing_list = list(missing)
            # Fetch in batches of 50 to prevent URI length limit issues
            for i in range(0, len(missing_list), 50):
                batch = missing_list[i:i+50]
                batch_str = ",".join(batch)
                loop = asyncio.get_event_loop()
                try:
                    data = await loop.run_in_executor(None, get_instruments, batch_str)
                    if data:
                        instruments_dict = {}
                        if 'instruments' in data:
                            for inst in data['instruments']:
                                sym = inst.get('symbol')
                                if sym:
                                    instruments_dict[sym] = inst

                        async with self.db_pool.acquire() as conn:
                            for sym in batch:
                                inst = instruments_dict.get(sym)
                                if not inst or 'fundamental' not in inst:
                                    # Cache dummy values so we don't spam API requests for invalid symbols
                                    self.fundamentals_cache[sym] = {
                                        'shares_outstanding': 0,
                                        'market_cap': 0,
                                        'pe_ratio': 0.0,
                                        'dividend_yield': 0.0,
                                        'vol_10d_avg': 1,
                                        'high_52wk': 0.0,
                                        'low_52wk': 0.0,
                                        'float_category': 'Unknown',
                                        'yesterday_high': yesterday_highs.get(sym, 0.0),
                                        'yesterday_close': yesterday_closes.get(sym, 0.0)
                                    }
                                    continue
                                
                                fund = inst['fundamental']
                                co_name = inst.get('description', '')
                                mkt_cap = int(fund.get('marketCap', 0))
                                shares_out = int(fund.get('sharesOutstanding', 0))
                                div_yield = fund.get('dividendYield', 0.0)
                                pe_ratio = fund.get('peRatio', 0.0)
                                pb_ratio = fund.get('pbRatio', 0.0)
                                beta = fund.get('beta', 0.0)
                                vol_1d = int(fund.get('avg1DayVolume') or fund.get('vol1DayAvg') or fund.get('vol1DayAverage') or 0)
                                vol_10d = int(fund.get('avg10DaysVolume') or fund.get('vol10DayAvg') or fund.get('vol10DayAverage') or 0)
                                vol_3m = int(fund.get('avg3MonthVolume') or fund.get('vol3MonthAvg') or fund.get('vol3MonthAverage') or 0)
                                high_52w = fund.get('high52') or fund.get('high52Week') or 0.0
                                low_52w = fund.get('low52') or fund.get('low52Week') or 0.0
                                
                                float_cat = "Unknown"
                                if shares_out:
                                    if shares_out <= 10_000_000: float_cat = "Micro-Float"
                                    elif shares_out <= 20_000_000: float_cat = "Low-Float"
                                    elif shares_out <= 50_000_000: float_cat = "Mid-Float"
                                    else: float_cat = "High-Float"
                                
                                await conn.execute("""
                                    INSERT INTO stock_fundamentals (
                                        symbol, company_name, shares_outstanding, market_cap,
                                        pe_ratio, pb_ratio, dividend_yield, beta,
                                        vol_1d_avg, vol_10d_avg, vol_3m_avg, high_52wk, low_52wk,
                                        float_category, updated_at
                                    ) VALUES (
                                        $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, NOW()
                                    ) ON CONFLICT (symbol) DO UPDATE SET
                                        company_name = EXCLUDED.company_name,
                                        shares_outstanding = EXCLUDED.shares_outstanding,
                                        market_cap = EXCLUDED.market_cap,
                                        pe_ratio = EXCLUDED.pe_ratio,
                                        pb_ratio = EXCLUDED.pb_ratio,
                                        dividend_yield = EXCLUDED.dividend_yield,
                                        beta = EXCLUDED.beta,
                                        vol_1d_avg = EXCLUDED.vol_1d_avg,
                                        vol_10d_avg = EXCLUDED.vol_10d_avg,
                                        vol_3m_avg = EXCLUDED.vol_3m_avg,
                                        high_52wk = EXCLUDED.high_52wk,
                                        low_52wk = EXCLUDED.low_52wk,
                                        float_category = EXCLUDED.float_category,
                                        updated_at = NOW()
                                """, sym, co_name, shares_out, mkt_cap,
                                    pe_ratio, pb_ratio, div_yield, beta,
                                    vol_1d, vol_10d, vol_3m, high_52w, low_52w,
                                    float_cat)
                                
                                self.fundamentals_cache[sym] = {
                                    'shares_outstanding': shares_out,
                                    'market_cap': mkt_cap,
                                    'pe_ratio': pe_ratio,
                                    'dividend_yield': div_yield,
                                    'vol_10d_avg': vol_10d or 1,
                                    'high_52wk': high_52w,
                                    'low_52wk': low_52w,
                                    'float_category': float_cat,
                                    'yesterday_high': yesterday_highs.get(sym, 0.0),
                                    'yesterday_close': yesterday_closes.get(sym, 0.0)
                                }
                                logger.info(f"Successfully loaded and cached fundamentals for {sym}")
                except Exception as e:
                    logger.error(f"Error fetching fundamentals from Schwab: {e}")
                
    async def get_candidate_symbols(self):
        """Fetch watchlist tickers and pre-market/active movers from database."""
        candidates = set()
        watchlist_tickers = set()
        self.watchlist_tags = {}
        self.catalyst_tags = {}
        self.last_hod_breakout_time = {}
        self.prev_session_high = {}
        
        # 1. Active Watchlist Tickers
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch("SELECT ticker, tags FROM watchlist")
            for r in rows:
                candidates.add(r['ticker'])
                watchlist_tickers.add(r['ticker'])
                tags_raw = r.get('tags')
                if isinstance(tags_raw, str):
                    try:
                        tags = json.loads(tags_raw)
                    except Exception:
                        tags = []
                elif isinstance(tags_raw, list):
                    tags = tags_raw
                else:
                    tags = []
                self.watchlist_tags[r['ticker']] = tags
        self.watchlist_symbols = watchlist_tickers

        # Fetch today's pump classifications
        today_date = datetime.now(pytz.timezone('US/Eastern')).date()
        try:
            async with self.db_pool.acquire() as conn:
                rows_pump = await conn.fetch("SELECT ticker, catalyst_tag FROM pump_classifications WHERE date = $1", today_date)
                for r in rows_pump:
                    self.catalyst_tags[r['ticker']] = r['catalyst_tag']
        except Exception as e:
            logger.error(f"Failed to fetch pump classifications: {e}")
                
        # 2. Daily runners (top daily gainers from today)
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch("SELECT ticker FROM daily_gainers WHERE date = $1", today_date)
            for r in rows:
                candidates.add(r['ticker'])
                
        # 3. Active movers from Live Gainers API (real-time HOD / momentum candidates)
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get("http://127.0.0.1:5000/api/gainers/live")
                if response.status_code == 200:
                    data = response.json()
                    gainers_list = data.get('gainers', [])
                    for g in gainers_list:
                        ticker = g.get('ticker')
                        if ticker:
                            candidates.add(ticker)
                    logger.info(f"Added {len(gainers_list)} tickers from live gainers API.")
        except Exception as e:
            logger.error(f"Failed to fetch live gainers API candidates: {e}")

        # 4. Fallback: Add some default high volume tickers if candidates list is still empty
        if not candidates:
            async with self.db_pool.acquire() as conn:
                rows = await conn.fetch("""
                    SELECT symbol FROM stock_fundamentals 
                    WHERE vol_10d_avg > 500000 AND market_cap < 10000000000
                    ORDER BY vol_10d_avg DESC LIMIT 50
                """)
                for r in rows:
                    candidates.add(r['symbol'])
                    
        return candidates

    async def update_subscriptions(self):
        """Dynamic subscription worker running every 5 minutes."""
        while True:
            try:
                candidates = await self.get_candidate_symbols()
                
                # Filter out candidates with missing fundamentals
                missing_fundamentals = [s for s in candidates if s not in self.fundamentals_cache]
                if missing_fundamentals:
                    await self.load_fundamentals(missing_fundamentals)
                
                # Calculate diffs
                to_sub = candidates - self.subscribed_symbols
                to_unsub = self.subscribed_symbols - candidates
                
                if to_sub:
                    logger.info(f"Subscribing to new symbols: {to_sub}")
                    # Subscribe Level 1 Quotes
                    # Fields: 0: LAST_PRICE, 1: BID_PRICE, 2: ASK_PRICE, 3: TOTAL_VOLUME, 4: HIGH_PRICE, 5: LOW_PRICE, 6: OPEN_PRICE
                    await self.stream_client.level_one_equity_add(list(to_sub))
                    self.subscribed_symbols.update(to_sub)
                    
                if to_unsub:
                    logger.info(f"Unsubscribing from cold symbols: {to_unsub}")
                    # Unsubscribe
                    await self.stream_client.level_one_equity_unsubs(list(to_unsub))
                    self.subscribed_symbols.difference_update(to_unsub)
                    for s in to_unsub:
                        self.fundamentals_cache.pop(s, None)
                        self.vwap_state.pop(s, None)
                        self.price_history_1m.pop(s, None)
                        
            except Exception as e:
                logger.error(f"Error in dynamic subscription task: {e}")
                
            await asyncio.sleep(60) # run every 60 seconds

    def calculate_confluence_score(self, symbol: str, alert_type: str, rvol: float = 0.0, now_et=None) -> tuple[int, str]:
        """Compute confluence score (0-100). Returns (score, tier)."""
        config = self.global_config or {}
        if now_et is None:
            now_et = datetime.now(pytz.timezone('America/New_York'))
        score = 0

        # 1. Watchlist presence bonus (NOT a gate — just a score boost)
        in_watchlist = symbol in self.watchlist_symbols
        if in_watchlist:
            score += config.get("watchlist_presence_weight", 20)

        # 2. Priority Tag (+20 points if watchlist item has a 'priority' tag)
        tags = self.watchlist_tags.get(symbol, [])
        has_priority_tag = False
        for t in tags:
            if 'priority' in str(t).lower():
                has_priority_tag = True
                break
        if has_priority_tag:
            score += config.get("watchlist_priority_tag_weight", 20)

        # 3. Catalyst tag quality
        cat_tag = self.catalyst_tags.get(symbol)
        if cat_tag == 'Confirmed Catalyst':
            score += config.get("catalyst_confirmed_weight", 25)
        elif cat_tag == 'Speculative':
            score += config.get("catalyst_speculative_weight", 15)
        elif cat_tag == 'Technical / No News':
            score += config.get("catalyst_technical_weight", 10)

        # 4. Float category
        fund = self.fundamentals_cache.get(symbol, {})
        float_cat = fund.get('float_category')
        if float_cat == 'Micro-Float':
            score += config.get("float_micro_weight", 20)
        elif float_cat == 'Low-Float':
            score += config.get("float_low_weight", 15)
        elif float_cat == 'Mid-Float':
            score += config.get("float_mid_weight", 10)

        # 5. Market session
        mkt_start = now_et.replace(hour=9, minute=30, second=0, microsecond=0)
        mkt_end   = now_et.replace(hour=16, minute=0, second=0, microsecond=0)
        if mkt_start <= now_et <= mkt_end:
            score += config.get("session_regular_weight", 15)   # Regular session
        elif now_et < mkt_start:
            score += config.get("session_pre_weight", 10)   # Pre-market
        else:
            score += config.get("session_post_weight", 5)    # Post-market

        # 6. Alert type weight
        if alert_type in ('NEAR_HOD_RADAR', 'VWAP_CROSSOVER', 'PREV_DAY_BREAKOUT',
                          'RUNNING_UP', 'BULL_FLAG'):
            score += config.get("alert_high_weight", 15)
        elif alert_type in ('VOLUME_SPIKE', 'MULTI_TF_CONFLUENCE'):
            score += config.get("alert_mid_weight", 10)
        elif alert_type in ('VOLATILITY_HALT', 'VOLATILITY_RESUME', 'HALT_RESUME_MOMENTUM'):
            score += config.get("alert_low_weight", 5)

        # 7. RVOL strength
        if rvol >= 5.0:
            score += config.get("rvol_high_weight", 15)
        elif rvol >= 3.0:
            score += config.get("rvol_mid_weight", 10)
        elif rvol >= 1.5:
            score += config.get("rvol_low_weight", 5)

        # Tier assignment
        t1_thresh = config.get("tier_1_threshold", 75)
        t2_thresh = config.get("tier_2_threshold", 45)
        if score >= t1_thresh:
            tier = 'Tier 1'
        elif score >= t2_thresh:
            tier = 'Tier 2'
        else:
            tier = 'Tier 3'

        return score, tier

    async def check_and_fire_alert(self, symbol, last_price, total_volume, rvol, gap_pct, alert_type, high_price=0.0, low_price=0.0):
        """Helper to run standard filters, cooldown DB checks, DB persistence, Redis broadcast, and Telegram alert."""
        config = self.global_config or {}
        # 0. Check if alert is enabled in config
        enabled_alerts = config.get("enabled_alerts", {})
        if not enabled_alerts.get(alert_type, True):
            logger.info(f"Refusing to fire alert: {alert_type} is disabled in global config.")
            return False

        fund = self.fundamentals_cache.get(symbol)
        if not fund:
            return False

        # Apply momentum filters (price $1.00 - $20.00, float < 100M shares, min 10% gain)
        is_watchlist = symbol in self.watchlist_symbols
        price_ok = 1.00 <= last_price <= 20.00
        if not price_ok:
            return False

        float_ok = fund['shares_outstanding'] < 100_000_000 # Using shares out as float proxy
        prev_close = fund.get('yesterday_close')
        pct_gain = ((last_price - prev_close) / prev_close * 100.0) if (prev_close and prev_close > 0) else gap_pct
        gain_ok = pct_gain >= 10.0 or gap_pct >= 10.0

        if not is_watchlist and not (float_ok and gain_ok):
            return False


        # Determine adaptive price increase threshold based on price buckets
        min_pct_increase_config = config.get("alert_min_pct_increase", 0.03)
        if last_price < 2.0:
            min_pct = 0.08  # 8%
        elif last_price < 5.0:
            min_pct = 0.05  # 5%
        elif last_price < 15.0:
            min_pct = min_pct_increase_config  # wired from config
        else:
            min_pct = 0.02  # 2%

        cooldown_mins = config.get("alert_min_time_cooldown_mins", 2)
        try:
            async with self.db_pool.acquire() as conn:
                result = await conn.fetchval(
                    "SELECT alerts.should_fire_alert($1, $2, $3, $4, $5, $6, $7, $8, $9)",
                    symbol, alert_type, last_price, timedelta(minutes=10), timedelta(seconds=10), 5,
                    min_pct, timedelta(minutes=cooldown_mins), 'percent'
                )
        except Exception as e:
            logger.error(f"Error querying should_fire_alert for {symbol}: {e}")
            result = 'ERROR'

        if result == 'OK':
            priority_score, priority_tier = self.calculate_confluence_score(symbol, alert_type, rvol=rvol)
            
            # Correlation / Grouping (30s rolling buffer)
            now_ts = time.time()
            if symbol in self.ticker_group_ids and now_ts - self.ticker_group_ids[symbol][1] < 30:
                group_id = self.ticker_group_ids[symbol][0]
            else:
                group_id = uuid.uuid4()
                self.ticker_group_ids[symbol] = (group_id, now_ts)

            # Already In Play suppression check
            suppressed_reason = None
            session_alerts = self.fired_alerts_session[symbol]
            if session_alerts:
                tiers_fired = [a["tier"] for a in session_alerts]
                has_tier1_fired = "Tier 1" in tiers_fired
                has_tier2_fired = "Tier 2" in tiers_fired
                
                # Suppress if lower/equal priority tier alert is triggered again unless price moved >5%
                if (has_tier1_fired or has_tier2_fired) and (priority_tier in ("Tier 2", "Tier 3") or (priority_tier == "Tier 1" and not has_tier1_fired)):
                    first_alert_price = session_alerts[0]["price"]
                    price_diff_pct = abs(last_price - first_alert_price) / first_alert_price
                    if price_diff_pct < 0.05:
                        suppressed_reason = "ALREADY_IN_PLAY"

            if alert_type == "NEAR_HOD_RADAR":
                self.last_hod_breakout_time[symbol] = now_ts

            v_state = self.vwap_state.get(symbol, {})
            vwap_ref = v_state['cum_vp'] / v_state['cum_vol'] if v_state.get('cum_vol', 0) > 0 else 0.0

            # Calculate context fields
            vwap_dist_pct = ((last_price - vwap_ref) / vwap_ref * 100.0) if vwap_ref > 0 else 0.0
            hod_val = high_price if high_price > 0 else last_price
            hod_dist_pct = ((last_price - hod_val) / hod_val * 100.0) if hod_val > 0 else 0.0
            catalyst_val = self.catalyst_tags.get(symbol, "Technical / No News")
            
            stop_price = last_price * 0.97
            if last_price > vwap_ref > 0 and vwap_ref >= last_price * 0.90:
                stop_price = vwap_ref
            elif low_price > 0 and low_price >= last_price * 0.90:
                stop_price = low_price
            stop_risk_pct = ((last_price - stop_price) / last_price * 100.0) if last_price > 0 else 0.0
                
            # Save alert (includes group_id and suppressed_reason)
            alert_db_row = await self.save_alert_to_db(
                symbol=symbol,
                price=last_price,
                volume=total_volume,
                rvol=rvol,
                gap_pct=gap_pct,
                float_shares=fund['shares_outstanding'],
                alert_type=alert_type,
                priority_score=priority_score,
                priority_tier=priority_tier,
                short_int_float=fund.get('short_int_float', 0.0),
                vwap_dist_pct=vwap_dist_pct,
                hod_dist_pct=hod_dist_pct,
                catalyst=catalyst_val,
                stop_price=stop_price,
                stop_risk_pct=stop_risk_pct,
                suppressed_reason=suppressed_reason,
                group_id=group_id
            )

            if suppressed_reason:
                logger.info(f"🔇 Alert {alert_type} for {symbol} suppressed: {suppressed_reason}")
                return True

            if priority_tier == 'Tier 3':
                logger.info(f"💾 Alert {alert_type} for {symbol} saved to DB only (Tier 3)")
                return True

            # Track in-session fired alerts
            self.fired_alerts_session[symbol].append({
                "time": now_ts,
                "price": last_price,
                "tier": priority_tier,
                "alert_type": alert_type
            })

            now = datetime.now(timezone.utc)
            bar_state = self.bars_1m.get(symbol)
            open_price_ref = bar_state['open'] if bar_state and bar_state.get('open') else 0.0
            daily_pct = ((last_price - open_price_ref) / open_price_ref * 100.0) if open_price_ref > 0 else 0.0

            history = self.completed_bars_1m.get(symbol, [])
            if history:
                avg_candle_vol = int(sum(c['volume'] for c in history) / len(history))
                last_candle_vol = history[-1]['volume'] if history else 0
            else:
                avg_candle_vol = 0
                last_candle_vol = bar_state['last_volume'] - bar_state.get('start_volume', 0) if bar_state else 0

            alert_payload = {
                'symbol': symbol,
                'price': last_price,
                'volume': total_volume,
                'rvol': round(rvol, 2),
                'gap_pct': round(gap_pct, 2),
                'float_shares': fund['shares_outstanding'],
                'float_category': fund.get('float_category', ''),
                'market_cap': fund.get('market_cap', 0),
                'daily_pct': round(daily_pct, 2),
                'candle_vol': last_candle_vol,
                'avg_candle_vol': avg_candle_vol,
                'vwap': round(vwap_ref, 4),
                'yesterday_high': fund.get('yesterday_high', 0.0),
                'alert_type': alert_type,
                'time': now.isoformat(),
                'priority_score': priority_score,
                'priority_tier': priority_tier,
                'alert_db_id': alert_db_row['id'] if alert_db_row else None,
                'alert_db_time': alert_db_row['alert_time'].isoformat() if alert_db_row else None,
                'strategy_label': STRATEGY_LABELS.get(alert_type, "Unknown"),
                'vwap_dist_pct': round(vwap_dist_pct, 2),
                'hod_dist_pct': round(hod_dist_pct, 2),
                'catalyst': catalyst_val,
                'stop_price': round(stop_price, 2),
                'stop_risk_pct': round(stop_risk_pct, 2)
            }

            if self._is_alerts_disabled():
                logger.info(
                    "[ALERTS_DISABLED] Redis publish + Telegram skipped for %s (%s)",
                    symbol, alert_type
                )
            else:
                redis_client.publish('screener:alerts', json.dumps(alert_payload))
                logger.info(f"🚨 ALERT FIRED: {symbol} @ ${last_price} ({alert_type}) | RVOL: {rvol:.2f}x | Tier: {priority_tier} (Score: {priority_score})")

                if priority_tier == 'Tier 1':
                    try:
                        celery_app.send_task(
                            "fastapi_app.tasks.alerts.send_telegram_alert_task",
                            args=[alert_payload]
                        )
                    except Exception as e:
                        logger.error(f"Failed to dispatch Telegram Celery task for {symbol}: {e}")
            return True
        else:
            if result != 'ERROR':
                logger.info(f"🔇 Alert {alert_type} for {symbol} suppressed: {result}")
            return False

    def _is_alerts_disabled(self) -> bool:
        if getattr(self, "db_pool", None) is not None:
            try:
                raw = redis_client.get("alerts:disabled")
                if raw is not None:
                    parsed = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
                    if isinstance(parsed, dict) and isinstance(parsed.get("disabled"), bool):
                        return parsed["disabled"]
            except Exception:
                pass
        cfg_val = self.global_config.get("alerts_disabled")
        if isinstance(cfg_val, bool):
            return cfg_val
        return ALERTS_DISABLED

    async def load_initial_config(self):
        try:
            async with self.db_pool.acquire() as conn:
                from fastapi_app.db.alert_config import fetch_alert_configs, fetch_alert_scoring_configs
                configs = await fetch_alert_configs(conn)
                scoring = await fetch_alert_scoring_configs(conn)
                
                self.configs = {cfg["alert_type"]: cfg for cfg in configs}
                
                new_config = {}
                enabled = {}
                for cfg in configs:
                    at = cfg["alert_type"]
                    enabled[at] = cfg.get("enabled", True)
                    if "rvol_min" in cfg:
                        new_config[f"rvol_min_{at}"] = cfg["rvol_min"]
                    if "cooldown_mins" in cfg:
                        new_config[f"cooldown_mins_{at}"] = cfg["cooldown_mins"]
                new_config["enabled_alerts"] = enabled
                for k, v in scoring.items():
                    new_config[k] = v
                self.global_config = new_config
                logger.info("Initial global config loaded successfully.")
        except Exception as e:
            logger.error(f"Failed to load initial config: {e}")

    async def refresh_config(self):
        if self.config_service is not None:
            try:
                configs = await self.config_service.get_alert_configs()
                scoring = await self.config_service.get_scoring_configs()
                
                self.configs = {cfg["alert_type"]: cfg for cfg in configs}
                
                new_config = {}
                enabled = {}
                for cfg in configs:
                    at = cfg["alert_type"]
                    enabled[at] = cfg.get("enabled", True)
                    if "rvol_min" in cfg:
                        new_config[f"rvol_min_{at}"] = cfg["rvol_min"]
                    if "cooldown_mins" in cfg:
                        new_config[f"cooldown_mins_{at}"] = cfg["cooldown_mins"]
                new_config["enabled_alerts"] = enabled
                for k, v in scoring.items():
                    new_config[k] = v
                self.global_config = new_config
            except Exception as e:
                logger.error(f"Failed to refresh config from service: {e}")
        else:
            await self.load_initial_config()

    async def poll_alert_config(self):
        while True:
            try:
                if self.db_pool is not None or self.config_service is not None:
                    await self.refresh_config()
            except Exception as e:
                logger.error(f"Error polling alert config: {e}")
            await asyncio.sleep(30)

    async def evaluate_and_fire_alert(self, symbol, last_price, total_volume, high_price, low_price, open_price):
        """Evaluate hybrid momentum filters and fire alerts via Postgres and Redis Pub/Sub."""
        fund = self.fundamentals_cache.get(symbol)
        if not fund:
            return

        # Reset previous day breakout set if date changed (Eastern Time)
        today_et = datetime.now(pytz.timezone('US/Eastern')).date()
        if self.current_date != today_et:
            self.current_date = today_et
            self.prev_day_breakout_fired.clear()

        # Build current SymbolState from in-memory dicts
        v_state = self.vwap_state.get(symbol, {'cum_vp': 0.0, 'cum_vol': 0, 'last_total_vol': 0, 'status': None})
        bars_1m = self.bars_1m.get(symbol)
        completed_bars = self.completed_bars_1m.get(symbol, [])
        prev_session_high = self.prev_session_high.get(symbol, 0.0)
        prev_day_fired = symbol in self.prev_day_breakout_fired
        last_hod_time = self.last_hod_breakout_time.get(symbol, 0)
        halt_resume_ts = self.halt_resume_times.get(symbol)

        symbol_state = SymbolState(
            symbol=symbol,
            vwap_state=v_state,
            bars_1m=bars_1m,
            completed_bars_1m=completed_bars,
            prev_session_high=prev_session_high,
            prev_day_breakout_fired=prev_day_fired,
            last_hod_breakout_time=last_hod_time,
            halt_resume_ts=halt_resume_ts
        )

        tick = QuoteTick(
            symbol=symbol,
            last_price=last_price,
            total_volume=total_volume,
            high_price=high_price,
            low_price=low_price,
            open_price=open_price
        )

        now_et = datetime.now(pytz.timezone('America/New_York'))

        # Delegate pure alert candidate evaluation to alert_detection_service
        candidates, new_state = evaluate_alerts(tick, symbol_state, fund, now_et=now_et)


        # Update in-memory state dicts from returned SymbolState
        self.vwap_state[symbol] = new_state.vwap_state
        if new_state.bars_1m:
            self.bars_1m[symbol] = new_state.bars_1m
        self.completed_bars_1m[symbol] = new_state.completed_bars_1m
        self.prev_session_high[symbol] = new_state.prev_session_high
        if new_state.prev_day_breakout_fired:
            self.prev_day_breakout_fired.add(symbol)

        # Dispatch side effects for all generated alert candidates
        for candidate in candidates:
            fired = await self.check_and_fire_alert(
                candidate.symbol,
                candidate.price,
                candidate.total_volume,
                candidate.rvol,
                candidate.gap_pct,
                candidate.alert_type,
                high_price=candidate.high_price,
                low_price=candidate.low_price
            )
            if fired and candidate.alert_type == "NEAR_HOD_RADAR":
                self.last_hod_breakout_time[symbol] = time.time()



        # Trigger 4: VWAP Support Hold & Bounce (Disabled: vwap bounces are noise)
        # if vwap > 0:
        #     completed_bars = self.completed_bars_1m.get(symbol, [])
        #     
        #     declining_volume = True
        #     expanding_volume = True
        #     if len(completed_bars) >= 2:
        #         declining_volume = completed_bars[-1]['volume'] <= completed_bars[-2]['volume']
        #         expanding_volume = completed_bars[-1]['volume'] > completed_bars[-2]['volume']
        # 
        #     v_state.setdefault('vwap_test', False)
        #     v_state.setdefault('vwap_low', None)
        # 
        #     if last_price < vwap:
        #         v_state['vwap_test'] = False
        #         v_state['vwap_low'] = None
        #     else:
        #         if vwap < last_price <= vwap * 1.005:
        #             if declining_volume:
        #                 if not v_state.get('vwap_test'):
        #                     v_state['vwap_test'] = True
        #                     v_state['vwap_low'] = last_price
        #                     logger.info(f"VWAP test activated for {symbol} at low {last_price}")
        #                 else:
        #                     v_state['vwap_low'] = min(v_state['vwap_low'], last_price)
        #         
        #         if v_state.get('vwap_test') and v_state.get('vwap_low') is not None:
        #             if last_price >= v_state['vwap_low'] * 1.01:
        #                 if expanding_volume:
        #                     await self.check_and_fire_alert(symbol, last_price, total_volume, rvol, gap_pct, "VWAP_BOUNCE")
        #                     v_state['vwap_test'] = False
        #                     v_state['vwap_low'] = None

    async def save_alert_to_db(self, symbol, price, volume, rvol, gap_pct, float_shares, alert_type, priority_score=0, priority_tier='Tier 3', short_int_float=None, vwap_dist_pct=0.0, hod_dist_pct=0.0, catalyst='Technical / No News', stop_price=0.0, stop_risk_pct=0.0, suppressed_reason=None, group_id=None):
        try:
            async with self.db_pool.acquire() as conn:
                row = await conn.fetchrow("""
                    INSERT INTO screener_alerts (
                        symbol, trigger_price, trigger_volume, rel_vol, gap_pct,
                        short_int_float, float_shares, alert_type, priority_score, priority_tier,
                        vwap_dist_pct, hod_dist_pct, catalyst, stop_price, stop_risk_pct,
                        suppressed_reason, group_id
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17)
                    RETURNING id, alert_time
                """, symbol, price, volume, rvol, gap_pct, short_int_float, float_shares, alert_type, priority_score, priority_tier, vwap_dist_pct, hod_dist_pct, catalyst, stop_price, stop_risk_pct, suppressed_reason, group_id)
                return row
        except Exception as e:
            logger.error(f"Failed to save alert for {symbol} to database: {e}")

    async def save_halt_to_db(self, symbol):
        try:
            async with self.db_pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO volatility_halts (ticker, halt_time, status)
                    VALUES ($1, NOW(), 'halted')
                """, symbol)
        except Exception as e:
            logger.error(f"Failed to save halt for {symbol} to database: {e}")

    async def save_resume_to_db(self, symbol):
        try:
            async with self.db_pool.acquire() as conn:
                await conn.execute("""
                    UPDATE volatility_halts
                    SET resume_time = NOW(), status = 'resumed'
                    WHERE ticker = $1 AND status = 'halted' AND resume_time IS NULL
                """, symbol)
        except Exception as e:
            logger.error(f"Failed to save resume for {symbol} to database: {e}")

    def on_level1_equity_message(self, message):
        """Callback for incoming quote updates from schwab-py StreamClient."""
        try:
            content = message.get('content', [])
            for item in content:
                symbol = item.get('key')
                if not symbol:
                    continue
                
                last_price = item.get('LAST_PRICE')
                total_volume = item.get('TOTAL_VOLUME')
                high_price = item.get('HIGH_PRICE')
                low_price = item.get('LOW_PRICE')
                open_price = item.get('OPEN_PRICE')
                bid_price = item.get('BID_PRICE')
                ask_price = item.get('ASK_PRICE')
                
                if last_price is not None:
                    self.last_known_price[symbol] = last_price
                if total_volume is not None:
                    self.last_known_volume[symbol] = total_volume
                if high_price is not None:
                    self.last_known_high[symbol] = high_price
                if low_price is not None:
                    self.last_known_low[symbol] = low_price
                if open_price is not None:
                    self.last_known_open[symbol] = open_price
                if bid_price is not None:
                    self.last_known_bid[symbol] = bid_price
                if ask_price is not None:
                    self.last_known_ask[symbol] = ask_price

                # Check for trading status / halts
                trading_status = item.get('TRADING_STATUS')
                if trading_status is not None:
                    status_str = str(trading_status).strip().upper()
                    if status_str == 'H':
                        # Check cooldown / state to avoid duplicate insert spam
                        now = time.time()
                        last_halt = self.halted_tickers.get(symbol)
                        if last_halt is None or (now - last_halt > 300):
                            self.halted_tickers[symbol] = now
                            asyncio.create_task(self.save_halt_to_db(symbol))
                            logger.info(f"⏸️ VOLATILITY HALT DETECTED: {symbol}")
                            
                            now_dt = datetime.now(timezone.utc)
                            lp = self.last_known_price.get(symbol, 0.0)
                            vol = self.last_known_volume.get(symbol, 0)
                            fund = self.fundamentals_cache.get(symbol, {})
                            float_shares = fund.get('shares_outstanding', 0)
                            halt_payload = {
                                'symbol': symbol,
                                'price': lp,
                                'volume': vol,
                                'rvol': 0.0,
                                'gap_pct': 0.0,
                                'float_shares': float_shares,
                                'alert_type': 'VOLATILITY_HALT',
                                'time': now_dt.isoformat()
                            }
                            redis_client.publish('screener:alerts', json.dumps(halt_payload))
                            try:
                                celery_app.send_task(
                                    "fastapi_app.tasks.alerts.send_telegram_alert_task",
                                    args=[halt_payload]
                                )
                            except Exception as e:
                                logger.error(f"Failed to dispatch Volatility Halt Celery task for {symbol}: {e}")
                    elif status_str in ('T', 'Q', 'ACTIVE', 'NORMAL') or status_str == '':
                        # If it was halted, mark it as resumed
                        if symbol in self.halted_tickers:
                            self.halted_tickers.pop(symbol, None)
                            # Record resume time for post-halt suppression window
                            self.halt_resume_times[symbol] = time.time()
                            asyncio.create_task(self.save_resume_to_db(symbol))
                            logger.info(f"▶️ VOLATILITY RESUME DETECTED: {symbol} (2-min HOD/VWAP suppression activated)")
                            
                            # Schedule 30s check for HALT_RESUME_MOMENTUM
                            resume_price = self.last_known_price.get(symbol, 0.0)
                            asyncio.create_task(self.schedule_halt_resume_momentum_check(symbol, resume_price))
                            
                            now_dt = datetime.now(timezone.utc)
                            lp = self.last_known_price.get(symbol, 0.0)
                            vol = self.last_known_volume.get(symbol, 0)
                            fund = self.fundamentals_cache.get(symbol, {})
                            float_shares = fund.get('shares_outstanding', 0)
                            resume_payload = {
                                'symbol': symbol,
                                'price': lp,
                                'volume': vol,
                                'rvol': 0.0,
                                'gap_pct': 0.0,
                                'float_shares': float_shares,
                                'alert_type': 'VOLATILITY_RESUME',
                                'time': now_dt.isoformat()
                            }
                            redis_client.publish('screener:alerts', json.dumps(resume_payload))
                            try:
                                celery_app.send_task(
                                    "fastapi_app.tasks.alerts.send_telegram_alert_task",
                                    args=[resume_payload]
                                )
                            except Exception as e:
                                logger.error(f"Failed to dispatch Volatility Resume Celery task for {symbol}: {e}")
                
                # Retrieve fully resolved fields from cache
                lp = self.last_known_price.get(symbol)
                vol = self.last_known_volume.get(symbol)
                hp = self.last_known_high.get(symbol, lp)
                lp_low = self.last_known_low.get(symbol, lp)
                op = self.last_known_open.get(symbol, lp)
                bid_val = self.last_known_bid.get(symbol)
                ask_val = self.last_known_ask.get(symbol)

                # Skip if basic price and volume are not yet known or outside bounds ($1-$20, min 10% gain)
                if lp is None or vol is None:
                    continue

                is_wl = symbol in self.watchlist_symbols
                if not is_wl:
                    if not (1.00 <= lp <= 20.00):
                        continue

                    fund_quote = self.fundamentals_cache.get(symbol)
                    prev_c = fund_quote.get('yesterday_close') if fund_quote else None
                    pct_gain_tick = ((lp - prev_c) / prev_c * 100.0) if (prev_c and prev_c > 0) else 0.0
                    if pct_gain_tick < 10.0 and symbol not in self.subscribed_symbols:
                        continue

                # Publish price tick for live_screener streaming fast-path
                try:
                    redis_client.publish('screener:quotes', json.dumps({
                        's': symbol,
                        'p': lp,
                        'v': vol,
                        'h': hp,
                        'l': lp_low,
                        'o': op,
                        'b': bid_val,
                        'a': ask_val,
                        't': time.time(),
                    }))
                except Exception:
                    pass  # Non-critical — fast-path degrades gracefully

                asyncio.create_task(self.evaluate_and_fire_alert(
                    symbol, lp, vol,
                    hp or lp,
                    lp_low or lp,
                    op or lp
                ))
        except Exception as e:
            logger.error(f"Error handling quote update: {e}")


    async def run(self):
        # 1. Establish DB pool
        await self.init_db()
        
        # Load initial config
        await self.load_initial_config()
        
        # 2. Get initial subscription symbols
        candidates = await self.get_candidate_symbols()
        logger.info(f"Initial subscription candidates: {candidates}")
        
        # 3. Load fundamentals
        await self.load_fundamentals(candidates)
        
        # 4. Login to streaming server
        logger.info("Logging into streaming server...")
        await self.stream_client.login()
        
        # 5. Subscribe to initial list
        # Fields: LAST_PRICE, BID_PRICE, ASK_PRICE, TOTAL_VOLUME, HIGH_PRICE, LOW_PRICE, OPEN_PRICE
        self.stream_client.add_level_one_equity_handler(self.on_level1_equity_message)
        await self.stream_client.level_one_equity_subs(list(candidates))
        self.subscribed_symbols.update(candidates)
        
        # 6. Launch background tasks
        asyncio.create_task(self.update_subscriptions())
        asyncio.create_task(self.poll_alert_config())
        asyncio.create_task(self.run_mtf_scanner_loop())
        
        # 7. Start the stream loop (runs indefinitely)
        logger.info("Starting Level 1 streaming client...")
        while True:
            await self.stream_client.handle_message()

    async def schedule_halt_resume_momentum_check(self, symbol, resume_price):
        # Record resume time for post-halt suppression window
        self.halt_resume_times[symbol] = time.time()
        await self.save_resume_to_db(symbol)
        logger.info(f"▶️ VOLATILITY RESUME DETECTED: {symbol} (2-min HOD/VWAP suppression activated)")
        
        await asyncio.sleep(30)
        fund = self.fundamentals_cache.get(symbol)
        if not fund or resume_price <= 0:
            return
        
        last_price = self.last_known_price.get(symbol, 0.0)
        if last_price <= 0:
            return
            
        history = self.completed_bars_1m.get(symbol, [])
        avg_20_vol = sum(c['volume'] for c in history[-20:]) / len(history[-20:]) if history else 0.0
        
        state = self.bars_1m.get(symbol)
        current_candle_vol = 0
        total_volume = self.vwap_state.get(symbol, {}).get('last_total_vol', 0)
        if state:
            current_candle_vol = total_volume - state['start_volume']
            
        rvol = 0.0
        if total_volume > 0:
            now_et = datetime.now(pytz.timezone('America/New_York'))
            cum_frac = self._get_cumulative_volume_fraction(now_et)
            vol_baseline = max(fund.get('vol_10d_avg', 0) * cum_frac, 5000)
            rvol = min(total_volume / vol_baseline, 99.9)

        gap_pct = 0.0
        prev_close = fund.get('yesterday_close')
        if prev_close:
            open_price = state['open'] if state else last_price
            gap_pct = ((open_price - prev_close) / prev_close) * 100.0

        if last_price >= resume_price * 1.01 and current_candle_vol >= 1.5 * max(avg_20_vol, 1):
            await self.check_and_fire_alert(symbol, last_price, total_volume, rvol, gap_pct, "HALT_RESUME_MOMENTUM", high_price=last_price, low_price=resume_price)

    async def run_mtf_scanner_loop(self):
        """
        Background task running every 60 seconds to compute MTF S/R levels and score active symbols.
        Publishes results to Redis 'screener:alerts' / 'screener:mtf_scanner' and updates market_service cache.
        """
        from services.mtf_sr_service import compute_sr_levels, score_mtf_momentum
        try:
            from services.market_service import set_mtf_scanner_state
        except ImportError:
            set_mtf_scanner_state = None

        logger.info("Starting Multi-Timeframe S/R Scanner loop (60s interval)...")
        await asyncio.sleep(10)  # Initial warm-up delay

        while True:
            try:
                symbols_to_scan = list(self.subscribed_symbols)
                in_play_results = []

                for symbol in symbols_to_scan:
                    lp = self.last_known_price.get(symbol, 0.0)
                    if lp <= 0:
                        continue

                    bars_1m = self.completed_bars_1m.get(symbol, [])
                    if not bars_1m or len(bars_1m) < 5:
                        continue

                    # Synthetic / cached 5-min bars from 1-min completed bars
                    bars_5m = []
                    for i in range(0, len(bars_1m), 5):
                        chunk = bars_1m[i:i+5]
                        if chunk:
                            bars_5m.append({
                                'open': chunk[0]['open'],
                                'high': max(c.get('high', c['close']) for c in chunk),
                                'low': min(c.get('low', c['close']) for c in chunk),
                                'close': chunk[-1]['close'],
                                'volume': sum(c.get('volume', 0) for c in chunk)
                            })

                    # Compute or retrieve S/R levels
                    fund = self.fundamentals_cache.get(symbol, {})
                    if symbol not in self.mtf_sr_cache:
                        daily_candles = [
                            {'close': fund.get('yesterday_close', lp * 0.95), 'high': fund.get('yesterday_high', lp * 1.02), 'low': lp * 0.90}
                        ] * 15
                        self.mtf_sr_cache[symbol] = compute_sr_levels(daily_candles, bars_5m)

                    sr_levels = self.mtf_sr_cache[symbol]
                    float_sh = fund.get('shares_outstanding')
                    total_vol = self.last_known_volume.get(symbol, sum(c.get('volume', 0) for c in bars_1m))
                    vol_10d = int(fund.get('vol_10d_avg') or fund.get('vol_3m_avg') or 0)
                    now_et = datetime.now(pytz.timezone('America/New_York'))
                    cum_frac = self._get_cumulative_volume_fraction(now_et)
                    if vol_10d > 0:
                        vol_baseline = max(vol_10d * cum_frac, 10000)
                        rvol_val = round(min(total_vol / vol_baseline, 99.9), 2)
                    else:
                        shares = fund.get('shares_outstanding') or 0
                        vol_baseline = max((shares * 0.05 if shares > 0 else 500000) * cum_frac, 10000)
                        rvol_val = round(min(total_vol / vol_baseline, 99.9), 2) if total_vol > 0 else 1.0
                    y_close = fund.get('yesterday_close', 0.0)
                    gap_val = round(((lp - y_close) / y_close) * 100.0, 2) if y_close > 0 else 0.0

                    res = score_mtf_momentum(
                        ticker=symbol,
                        sr_levels=sr_levels,
                        df_1min=bars_1m,
                        last_price=lp,
                        float_shares=float_sh,
                        rvol=rvol_val,
                        gap_pct=gap_val,
                        total_volume=total_vol,
                        company_name=fund.get('company_name'),
                        sector=fund.get('sector')
                    )

                    if res['mtf_in_play']:
                        in_play_results.append(res)

                # Sort by score descending
                in_play_results.sort(key=lambda x: x['score'], reverse=True)
                self.mtf_in_play_active = in_play_results

                if set_mtf_scanner_state:
                    set_mtf_scanner_state(in_play_results)

                # Publish payload to Redis
                try:
                    payload = {
                        'type': 'MTF_SCANNER_UPDATE',
                        'timestamp': time.time(),
                        'in_play': in_play_results
                    }
                    redis_client.publish('screener:alerts', json.dumps(payload))
                except Exception as pub_err:
                    logger.warning(f"Failed to publish MTF scanner state to Redis: {pub_err}")

            except Exception as e:
                logger.error(f"Error in MTF scanner loop iteration: {e}")

            await asyncio.sleep(60)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(name)s: %(message)s')
    try:
        streamer = SchwabStreamer()
        asyncio.run(streamer.run())
    except KeyboardInterrupt:
        logger.info("Streamer stopped by user.")
    except Exception as e:
        err_str = str(e).lower()
        if "token" in err_str or "auth" in err_str or isinstance(e, FileNotFoundError):
            logger.critical(
                f"🚨 SCHWAB AUTH FAILURE: {e}\n"
                "Schwab OAuth token is missing or expired. Please run 'python3 schwab_auth_setup.py' to re-authenticate.\n"
                "Pausing 60s before exiting to prevent PM2 crash-cycling..."
            )
            time.sleep(60)
        else:
            logger.error(f"Streamer process exited with error: {e}")
            time.sleep(10)
        sys.exit(1)


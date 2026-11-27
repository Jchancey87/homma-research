#!/usr/bin/env python3
"""
Backfill top N qualified daily gainers per trading day across a date range
with full historical enrichment (OHLCV, profile, Schwab technicals/1m premarket,
yfinance fundamentals, and catalyst tags).
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import sys
import time as time_mod
from datetime import datetime, time as dt_time, timedelta, timezone
from pathlib import Path

import httpx
import pandas as pd
import yfinance as yf
from dotenv import load_dotenv

_backend = os.path.normpath(os.path.join(os.path.dirname(__file__), '..'))
_repo = os.path.dirname(_backend)
if _repo not in sys.path:
    sys.path.insert(0, _repo)
if _backend not in sys.path:
    sys.path.insert(0, _backend)

load_dotenv(os.path.join(_backend, '.env'))

from jobs.ingest_gainers import (
    MAX_FLOAT_M,
    MAX_MARKET_CAP,
    MAX_PRICE,
    MIN_GAP_PCT,
    MIN_PRICE,
    MIN_RVOL,
    _classify_news,
    write_gainers,
)
from services.fmp_service import get_company_profile
from services.pump_classifier import classify_catalyst
from services.schwab_client import (
    get_price_history_every_day,
    get_price_history_every_minute,
)
from validation import EASTERN_TZ

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
)
log = logging.getLogger('backfill_gainers')

POLYGON_MIN_INTERVAL_S = 12.5
POLYGON_RETRY_SLEEP_S = 65.0
POLYGON_MAX_RETRIES = 4
MIN_PREMARKET_SCHWAB_DATE = '2026-10-08'
MAX_CANDIDATES_PER_DAY = 40
MAX_FMP_FALLBACK_TICKERS = 80


def _clean_float(val, ndigits: int | None = None) -> float | None:
    """Convert numeric value to finite Python float or None."""
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return round(f, ndigits) if ndigits is not None else f
    except (TypeError, ValueError):
        return None


def _weekdays_between(start_str: str, end_str: str) -> list[str]:
    """Return all Monday-Friday dates from start_str through end_str inclusive."""
    start_dt = datetime.strptime(start_str, '%Y-%m-%d').date()
    end_dt = datetime.strptime(end_str, '%Y-%m-%d').date()
    days: list[str] = []
    cur = start_dt
    while cur <= end_dt:
        if cur.weekday() < 5:
            days.append(cur.strftime('%Y-%m-%d'))
        cur += timedelta(days=1)
    return days


class PolygonGroupedFetcher:
    """Rate-limited, disk-cached fetcher for Polygon Grouped Daily US stocks."""

    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.api_key = os.getenv('POLYGON_API_KEY', '')
        self._last_http_ts = 0.0

    def get_day(self, date_str: str) -> dict[str, dict]:
        """Load grouped daily bars from cache or Polygon API."""
        cache_path = self.cache_dir / f'{date_str}.json'
        if cache_path.exists():
            with open(cache_path, 'r', encoding='utf-8') as f:
                return json.load(f)

        if not self.api_key:
            raise RuntimeError('POLYGON_API_KEY is not configured')

        url = (
            f'https://api.polygon.io/v2/aggs/grouped/locale/us/market/stocks/{date_str}'
            f'?adjusted=true&apiKey={self.api_key}'
        )

        for attempt in range(1, POLYGON_MAX_RETRIES + 2):
            elapsed = time_mod.monotonic() - self._last_http_ts
            if self._last_http_ts > 0 and elapsed < POLYGON_MIN_INTERVAL_S:
                time_mod.sleep(POLYGON_MIN_INTERVAL_S - elapsed)

            self._last_http_ts = time_mod.monotonic()
            try:
                resp = httpx.get(url, timeout=20.0)
            except Exception as exc:
                log.warning(f'[Polygon {date_str}] request error (attempt {attempt}): {exc}')
                if attempt <= POLYGON_MAX_RETRIES:
                    time_mod.sleep(POLYGON_RETRY_SLEEP_S)
                    continue
                raise

            if resp.status_code == 200:
                payload = resp.json()
                grouped = {
                    item['T']: item
                    for item in payload.get('results', [])
                    if 'T' in item
                }
                with open(cache_path, 'w', encoding='utf-8') as f:
                    json.dump(grouped, f)
                log.info(f'[Polygon {date_str}] fetched & cached {len(grouped)} bars')
                return grouped

            if resp.status_code == 429 or resp.status_code >= 500:
                log.warning(
                    f'[Polygon {date_str}] HTTP {resp.status_code} '
                    f'(attempt {attempt}); sleeping {POLYGON_RETRY_SLEEP_S}s'
                )
                if attempt <= POLYGON_MAX_RETRIES:
                    time_mod.sleep(POLYGON_RETRY_SLEEP_S)
                    continue

            raise RuntimeError(
                f'Polygon grouped daily failed for {date_str}: HTTP {resp.status_code} {resp.text[:200]}'
            )

        return {}

    def find_prior_trading_day(self, start_str: str) -> tuple[str | None, dict[str, dict]]:
        """Walk back up to 5 weekdays before start_str to find a non-empty trading day."""
        cur = datetime.strptime(start_str, '%Y-%m-%d').date()
        checked = 0
        while checked < 5:
            cur -= timedelta(days=1)
            if cur.weekday() >= 5:
                continue
            checked += 1
            d_str = cur.strftime('%Y-%m-%d')
            grouped = self.get_day(d_str)
            if grouped:
                return d_str, grouped
        return None, {}


class HistoricalEnricher:
    """Caches per-ticker profiles, daily bars, fundamentals, and news across backfill days."""

    def __init__(self, cache_dir: Path):
        self.profile_cache_path = cache_dir / 'profiles_cache.json'
        self.profile_cache: dict[str, list | tuple] = {}
        if self.profile_cache_path.exists():
            try:
                with open(self.profile_cache_path, 'r', encoding='utf-8') as f:
                    self.profile_cache = json.load(f)
            except Exception:
                self.profile_cache = {}

        self.daily_bars_cache: dict[str, pd.DataFrame] = {}
        self.yf_fundamentals_cache: dict[str, dict] = {}
        self.yf_news_cache: dict[str, list[tuple[str, str]]] = {}
        self.fmp_calls = 0
        self.fmp_exhausted = False

    def save_profiles(self) -> None:
        """Persist profile cache to disk for resume speed."""
        try:
            with open(self.profile_cache_path, 'w', encoding='utf-8') as f:
                json.dump(self.profile_cache, f)
        except Exception as exc:
            log.debug(f'Failed to persist profile cache: {exc}')

    def get_profile(self, ticker: str) -> tuple[float | None, str | None, float | None, float | None, float | None]:
        """Return (float_shares, sector, market_cap, shares_outstanding, avg_volume)."""
        if ticker in self.profile_cache:
            vals = self.profile_cache[ticker]
            return vals[0], vals[1], vals[2], vals[3], vals[4]

        float_shares = None
        sector = None
        market_cap = None
        shares_outstanding = None
        avg_volume = None

        try:
            info = yf.Ticker(ticker).info or {}
            float_shares = _clean_float(info.get('floatShares'))
            sector = info.get('sector') or info.get('industry')
            market_cap = _clean_float(info.get('marketCap'))
            shares_outstanding = _clean_float(info.get('sharesOutstanding'))
            avg_volume = _clean_float(info.get('averageVolume') or info.get('averageDailyVolume10Day'))
        except Exception as exc:
            log.debug(f'[{ticker}] yfinance info failed: {exc}')

        if (
            (float_shares is None or sector is None or market_cap is None)
            and not self.fmp_exhausted
            and self.fmp_calls < MAX_FMP_FALLBACK_TICKERS
        ):
            self.fmp_calls += 1
            try:
                prof = get_company_profile(ticker) or {}
                if not prof and self.fmp_calls >= 5:
                    # Avoid burning quota if FMP rejects/throttles repeatedly
                    pass
                if float_shares is None:
                    float_shares = _clean_float(prof.get('float_shares'))
                if sector is None:
                    sector = prof.get('sector') or prof.get('industry')
                if market_cap is None:
                    market_cap = _clean_float(prof.get('market_cap'))
                if shares_outstanding is None:
                    shares_outstanding = _clean_float(prof.get('shares_outstanding'))
                if avg_volume is None:
                    avg_volume = _clean_float(prof.get('avg_volume'))
            except Exception as exc:
                log.debug(f'[{ticker}] FMP fallback failed: {exc}')
                if '429' in str(exc):
                    self.fmp_exhausted = True

        result = (float_shares, sector, market_cap, shares_outstanding, avg_volume)
        self.profile_cache[ticker] = list(result)
        return result

    def get_daily_df(self, ticker: str) -> pd.DataFrame:
        """Fetch and cache Schwab daily candles with Eastern date_str column."""
        if ticker in self.daily_bars_cache:
            return self.daily_bars_cache[ticker]

        try:
            candles = get_price_history_every_day(ticker)
        except Exception as exc:
            log.warning(f'[{ticker}] Schwab daily bars failed: {exc}')
            candles = []

        if not candles:
            df = pd.DataFrame()
        else:
            df = pd.DataFrame(candles)
            if not df.empty and 'datetime' in df.columns:
                df['date_str'] = df['datetime'].apply(
                    lambda ts: datetime.fromtimestamp(ts / 1000.0, tz=timezone.utc)
                    .astimezone(EASTERN_TZ)
                    .strftime('%Y-%m-%d')
                )
                df = df.sort_values('date_str').drop_duplicates(subset=['date_str'], keep='last')
            else:
                df = pd.DataFrame()

        self.daily_bars_cache[ticker] = df
        return df

    def get_daily_technicals(self, ticker: str, target_date: str) -> dict:
        """Compute ATR-14, SMA-20, SMA-50 as of target_date using historical daily bars."""
        df = self.get_daily_df(ticker)
        if df.empty:
            return {'atr_14': None, 'sma_20': None, 'sma_50': None}

        df_upto = df[df['date_str'] <= target_date].copy()
        if df_upto.empty:
            return {'atr_14': None, 'sma_20': None, 'sma_50': None}

        df_upto['prev_close'] = df_upto['close'].shift(1)
        df_upto['h_l'] = df_upto['high'] - df_upto['low']
        df_upto['h_pc'] = (df_upto['high'] - df_upto['prev_close']).abs()
        df_upto['l_pc'] = (df_upto['low'] - df_upto['prev_close']).abs()
        df_upto['tr'] = df_upto[['h_l', 'h_pc', 'l_pc']].max(axis=1)

        df_upto['atr_14'] = df_upto['tr'].rolling(window=14).mean()
        df_upto['sma_20'] = df_upto['close'].rolling(window=20).mean()
        df_upto['sma_50'] = df_upto['close'].rolling(window=50).mean()

        latest = df_upto.iloc[-1]
        return {
            'atr_14': _clean_float(latest['atr_14']),
            'sma_20': _clean_float(latest['sma_20']),
            'sma_50': _clean_float(latest['sma_50']),
        }

    def get_1min_metrics(self, ticker: str, target_date: str) -> dict:
        """Compute premarket high/low/volume and pct_above_vwap strictly for target_date."""
        out = {
            'premarket_high': None,
            'premarket_low': None,
            'premarket_volume': None,
            'pct_above_vwap': None,
        }
        if target_date < MIN_PREMARKET_SCHWAB_DATE:
            return out

        try:
            start_dt = datetime.strptime(target_date, '%Y-%m-%d')
            end_dt = start_dt + timedelta(days=1)
            min_candles = get_price_history_every_minute(
                ticker, start_datetime=start_dt, end_datetime=end_dt
            )
            if not min_candles:
                return out

            df_min = pd.DataFrame(min_candles)
            if df_min.empty or 'datetime' not in df_min.columns:
                return out

            df_min['dt'] = df_min['datetime'].apply(
                lambda ts: datetime.fromtimestamp(ts / 1000.0, tz=timezone.utc).astimezone(EASTERN_TZ)
            )
            df_min = df_min[df_min['dt'].dt.strftime('%Y-%m-%d') == target_date]
            if df_min.empty:
                return out

            pre_df = df_min[df_min['dt'].dt.time < dt_time(9, 30)]
            reg_df = df_min[
                (df_min['dt'].dt.time >= dt_time(9, 30))
                & (df_min['dt'].dt.time <= dt_time(16, 0))
            ]

            if not pre_df.empty:
                out['premarket_high'] = _clean_float(pre_df['high'].max())
                out['premarket_low'] = _clean_float(pre_df['low'].min())
                out['premarket_volume'] = _clean_float(pre_df['volume'].sum())

            if not reg_df.empty:
                reg_df = reg_df.copy()
                reg_df['typical_price'] = (reg_df['high'] + reg_df['low'] + reg_df['close']) / 3.0
                total_vp = (reg_df['typical_price'] * reg_df['volume']).sum()
                total_v = reg_df['volume'].sum()
                vwap_val = total_vp / total_v if total_v > 0 else None
                if vwap_val:
                    above_cnt = (reg_df['close'] > vwap_val).sum()
                    out['pct_above_vwap'] = _clean_float(above_cnt / len(reg_df))
        except Exception as exc:
            log.debug(f'[{ticker}] 1-min metrics failed for {target_date}: {exc}')

        return out

    def get_yf_fundamentals(self, ticker: str) -> dict:
        """Fetch and cache yfinance quarterly fundamentals and dilution risk."""
        if ticker in self.yf_fundamentals_cache:
            return dict(self.yf_fundamentals_cache[ticker])

        metrics = {
            'cash': None,
            'net_income': None,
            'operating_cash_flow': None,
            'runway_months': None,
            'dilution_risk': 'Low',
        }

        try:
            t = yf.Ticker(ticker)
            bs = t.quarterly_balance_sheet
            fin = t.quarterly_financials
            cf = t.quarterly_cashflow

            cash_val = None
            if bs is not None and not bs.empty:
                for k in [
                    'Cash Cash Equivalents And Short Term Investments',
                    'Cash And Cash Equivalents',
                    'Cash Financial',
                    'Cash',
                ]:
                    if k in bs.index:
                        val = bs.loc[k].dropna()
                        if not val.empty:
                            cash_val = _clean_float(val.iloc[0])
                            break
            metrics['cash'] = cash_val

            net_income_val = None
            if fin is not None and not fin.empty:
                for k in ['Net Income', 'Net Income Common Stockholders']:
                    if k in fin.index:
                        val = fin.loc[k].dropna()
                        if not val.empty:
                            net_income_val = _clean_float(val.iloc[0])
                            break
            metrics['net_income'] = net_income_val

            ocf_val = None
            if cf is not None and not cf.empty:
                for k in ['Operating Cash Flow', 'Cash Flow From Operating Activities']:
                    if k in cf.index:
                        val = cf.loc[k].dropna()
                        if not val.empty:
                            ocf_val = _clean_float(val.iloc[0])
                            break
            metrics['operating_cash_flow'] = ocf_val

            burn = None
            if ocf_val and ocf_val < 0:
                burn = abs(ocf_val)
            elif net_income_val and net_income_val < 0:
                burn = abs(net_income_val)

            runway_months = None
            if cash_val is not None and burn:
                runway_months = _clean_float((cash_val / burn) * 3.0)
                metrics['runway_months'] = runway_months

            shares_history: dict[str, float] = {}
            if bs is not None and not bs.empty:
                for k in ['Ordinary Shares Number', 'Share Issued']:
                    if k in bs.index:
                        row = bs.loc[k].dropna()
                        for d_idx, val in row.items():
                            cleaned = _clean_float(val)
                            if cleaned is not None:
                                shares_history[str(d_idx).split()[0]] = cleaned
                        break

            dilution = 'Low'
            if runway_months is not None and runway_months < 6:
                dilution = '🔴 HIGH'
            elif len(shares_history) > 1:
                dates_sorted = sorted(shares_history.keys())
                first_shares = shares_history[dates_sorted[0]]
                last_shares = shares_history[dates_sorted[-1]]
                if first_shares > 0:
                    if last_shares > first_shares * 1.10:
                        dilution = '🔴 HIGH'
                    elif last_shares > first_shares * 1.02:
                        dilution = '🟡 MODERATE'
            metrics['dilution_risk'] = dilution
        except Exception as exc:
            log.debug(f'[{ticker}] yfinance fundamentals failed: {exc}')

        self.yf_fundamentals_cache[ticker] = dict(metrics)
        return metrics

    def get_news_for_date(self, ticker: str, target_date: str) -> tuple[str | None, bool]:
        """Check cached yfinance news for a headline within [target_date - 1d, target_date + 1d]."""
        if ticker not in self.yf_news_cache:
            parsed: list[tuple[str, str]] = []
            try:
                raw = yf.Ticker(ticker).news or []
                for item in raw[:30]:
                    title = (
                        item.get('title')
                        or (item.get('content') or {}).get('title', '')
                        or ''
                    ).strip()
                    if not title:
                        continue

                    pub_dt = None
                    ts = item.get('providerPublishTime')
                    if ts and isinstance(ts, (int, float)) and ts > 1_000_000:
                        pub_dt = datetime.fromtimestamp(ts, tz=timezone.utc)

                    if pub_dt is None:
                        s = (item.get('content') or {}).get('pubDate', '') or item.get('displayTime', '')
                        if s:
                            try:
                                pub_dt = datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(timezone.utc)
                            except ValueError:
                                pass

                    if pub_dt is not None:
                        pub_date_str = pub_dt.astimezone(EASTERN_TZ).strftime('%Y-%m-%d')
                        parsed.append((pub_date_str, title))
            except Exception as exc:
                log.debug(f'[{ticker}] yfinance news failed: {exc}')
            self.yf_news_cache[ticker] = parsed

        target_d = datetime.strptime(target_date, '%Y-%m-%d').date()
        min_d = (target_d - timedelta(days=1)).strftime('%Y-%m-%d')
        max_d = (target_d + timedelta(days=1)).strftime('%Y-%m-%d')

        for pub_date_str, title in self.yf_news_cache[ticker]:
            if min_d <= pub_date_str <= max_d:
                return title, bool(_classify_news(title))

        return None, False


def _screen_day_candidates(
    grouped: dict[str, dict],
    prev_grouped: dict[str, dict],
) -> list[dict]:
    """Screen Polygon grouped bars against prior day bars and sort by extended_change_pct."""
    candidates: list[dict] = []
    for ticker, bar in grouped.items():
        if len(ticker) > 5 or '/' in ticker or '.' in ticker:
            continue
        prev_bar = prev_grouped.get(ticker)
        if not prev_bar:
            continue

        prev_c = prev_bar.get('c', 0) or 0
        open_px = bar.get('o', 0) or 0
        close_px = bar.get('c', 0) or 0
        vol = bar.get('v', 0) or 0

        if prev_c <= 0 or close_px < MIN_PRICE or close_px > MAX_PRICE or vol < 50_000:
            continue

        gap_pct = round(((open_px - prev_c) / prev_c) * 100.0, 2)
        extended_change_pct = round(((close_px - prev_c) / prev_c) * 100.0, 2)

        if gap_pct >= MIN_GAP_PCT or extended_change_pct >= MIN_GAP_PCT:
            candidates.append(
                {
                    'ticker': ticker,
                    'bar': bar,
                    'prev_bar': prev_bar,
                    'prev_close': prev_c,
                    'open_px': open_px,
                    'close_px': close_px,
                    'vol': vol,
                    'gap_pct': gap_pct,
                    'extended_change_pct': extended_change_pct,
                }
            )

    candidates.sort(
        key=lambda c: (c['extended_change_pct'], c['gap_pct']),
        reverse=True,
    )
    return candidates


def _enrich_qualified_day(
    target_date: str,
    grouped: dict[str, dict],
    prev_grouped: dict[str, dict],
    enricher: HistoricalEnricher,
    top_n: int,
) -> list[dict]:
    """Select top N qualified gainers for target_date and build full enriched DB payloads."""
    raw_candidates = _screen_day_candidates(grouped, prev_grouped)
    if not raw_candidates:
        return []

    spy_bar = grouped.get('SPY', {})
    spy_return = None
    if spy_bar and spy_bar.get('o') and spy_bar.get('c') and spy_bar['o'] > 0:
        spy_return = ((spy_bar['c'] - spy_bar['o']) / spy_bar['o']) * 100.0

    qualified: list[dict] = []
    for cand in raw_candidates[:MAX_CANDIDATES_PER_DAY]:
        if len(qualified) >= top_n:
            break

        ticker = cand['ticker']
        float_shares, sector, market_cap, shares_out, profile_avg_vol = enricher.get_profile(ticker)

        if float_shares and float_shares > MAX_FLOAT_M * 1e6:
            continue
        if market_cap and market_cap > MAX_MARKET_CAP:
            continue

        daily_df = enricher.get_daily_df(ticker)
        hist_avg_vol = None
        if not daily_df.empty:
            df_prior = daily_df[daily_df['date_str'] < target_date]
            if len(df_prior) >= 5:
                hist_avg_vol = _clean_float(df_prior.tail(20)['volume'].mean())

        avg_vol = hist_avg_vol or profile_avg_vol
        prev_vol = cand['prev_bar'].get('v') or 0
        rvol_base = avg_vol or prev_vol or 0
        rvol = round(cand['vol'] / rvol_base, 2) if rvol_base > 0 else None

        if rvol is not None and rvol < MIN_RVOL:
            continue

        bar = cand['bar']
        high_px = _clean_float(bar.get('h'))
        low_px = _clean_float(bar.get('l'))
        vwap = _clean_float(bar.get('vw'))
        close_px = cand['close_px']
        open_px = cand['open_px'] or cand['prev_close']
        prev_close = cand['prev_close']
        vol = cand['vol']

        dollar_volume = round(close_px * vol, 0) if vol else None
        if high_px and low_px and high_px > low_px:
            close_location = round((close_px - low_px) / (high_px - low_px), 3)
        else:
            close_location = None

        rs_vs_spy = round(cand['gap_pct'] - spy_return, 2) if spy_return is not None else None
        technicals = enricher.get_daily_technicals(ticker, target_date)
        intraday = enricher.get_1min_metrics(ticker, target_date)
        fundamentals = enricher.get_yf_fundamentals(ticker)
        headline, news_fresh = enricher.get_news_for_date(ticker, target_date)

        catalyst = classify_catalyst(
            {
                'news_headline': headline,
                'gap_pct': cand['gap_pct'],
                'rvol_15m': rvol,
            }
        )

        qualified.append(
            {
                'ticker': ticker,
                'gap_pct': cand['gap_pct'],
                'extended_change_pct': cand['extended_change_pct'],
                'float_shares': float_shares,
                'rvol_15m': rvol,
                'sector': sector,
                'market_cap': market_cap,
                'news_headline': headline,
                'news_fresh': news_fresh,
                'catalyst': catalyst,
                'close_price': round(close_px, 4),
                'open_price': round(open_px, 4),
                'high_price': round(high_px, 4) if high_px else None,
                'low_price': round(low_px, 4) if low_px else None,
                'prev_close': round(prev_close, 4),
                'vwap': round(vwap, 4) if vwap else None,
                'dollar_volume': dollar_volume,
                'close_location': close_location,
                'rs_vs_spy': rs_vs_spy,
                'shares_outstanding': shares_out,
                'avg_volume': _clean_float(avg_vol),
                **technicals,
                **intraday,
                **fundamentals,
            }
        )

    return qualified


def main() -> None:
    parser = argparse.ArgumentParser(description='Backfill top N historical gainers per trading day')
    parser.add_argument('--start', default='2026-09-17', help='Start date YYYY-MM-DD')
    parser.add_argument('--end', default='2026-11-25', help='End date YYYY-MM-DD')
    parser.add_argument('--top', type=int, default=5, help='Top gainers per day')
    parser.add_argument(
        '--cache-dir',
        default=os.path.join(_backend, 'scratch', 'polygon_cache'),
        help='Directory to cache Polygon grouped daily JSON files',
    )
    parser.add_argument('--dry-run', action='store_true', help='Print gainers without writing to DB')
    args = parser.parse_args()

    cache_dir = Path(args.cache_dir)
    fetcher = PolygonGroupedFetcher(cache_dir)
    enricher = HistoricalEnricher(cache_dir)

    prior_date, prev_grouped = fetcher.find_prior_trading_day(args.start)
    if not prev_grouped:
        raise RuntimeError(f'Could not find prior trading day before {args.start}')
    log.info(f'Seeded prior trading day {prior_date} ({len(prev_grouped)} bars)')

    weekdays = _weekdays_between(args.start, args.end)
    log.info(f'Processing {len(weekdays)} weekdays from {args.start} to {args.end} (top {args.top}/day)')

    total_written = 0
    trading_days = 0
    fewer_than_target: list[tuple[str, int]] = []

    for d_str in weekdays:
        grouped = fetcher.get_day(d_str)
        if not grouped:
            log.info(f'[{d_str}] Market holiday / no grouped bars — skipping')
            continue

        trading_days += 1
        qualified = _enrich_qualified_day(d_str, grouped, prev_grouped, enricher, args.top)
        enricher.save_profiles()

        if len(qualified) < args.top:
            fewer_than_target.append((d_str, len(qualified)))

        tickers_summary = [
            f"{g['ticker']}(ext={g['extended_change_pct']}%,gap={g['gap_pct']}%,rvol={g['rvol_15m']})"
            for g in qualified
        ]

        if args.dry_run:
            log.info(f'[{d_str}] DRY RUN ({len(qualified)}): {", ".join(tickers_summary)}')
            for g in qualified:
                log.info(f'  {g}')
        else:
            if qualified:
                inserted, _ = write_gainers(qualified, d_str)
                total_written += inserted
                log.info(f'[{d_str}] Wrote {inserted}/{len(qualified)}: {", ".join(tickers_summary)}')
            else:
                log.warning(f'[{d_str}] No qualified gainers found')

        prev_grouped = grouped

    log.info(
        f'Backfill complete: trading_days={trading_days}, total_written={total_written}, '
        f'fmp_calls={enricher.fmp_calls}, short_days={fewer_than_target}'
    )


if __name__ == '__main__':
    main()

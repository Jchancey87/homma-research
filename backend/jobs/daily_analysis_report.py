#!/usr/bin/env python3
"""
Daily deep analysis report job.
Queries the database for today's top 10 gainers of the extended hours session,
runs an AI continuation/catalyst analysis to select the top 5 continuation candidates,
calculates key technical price levels for next-day level alerts,
generates multi-panel candlestick charts with visual alert levels overlay,
and emails the formatted digest with inline chart images.

Triggered by cron at 8:20 PM Mon–Fri:
  20 20 * * 1-5 /opt/trading-journal/venv/bin/python /opt/trading-journal/backend/jobs/daily_analysis_report.py

Usage:
  python daily_analysis_report.py [--date 2026-08-26] [--dry-run] [--ticker CRE] [--save-watchlist]
"""

import sys
import os
import argparse
import logging
import json
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.image import MIMEImage
from datetime import datetime, timezone, date as date_cls
from typing import List, Dict, Optional, Tuple, Any

# Allow imports from backend/ and repo root
_backend = os.path.normpath(os.path.join(os.path.dirname(__file__), '..'))
_repo = os.path.dirname(_backend)
if _repo not in sys.path:
    sys.path.insert(0, _repo)
if _backend not in sys.path:
    sys.path.insert(0, _backend)

import yfinance as yf
import pandas as pd
import markdown

from database import get_connection
from config import Config
from llm.llm_client import get_continuation_analysis, get_deep_analysis_report
from validation import EASTERN_TZ, normalize_ticker
from services.fmp_service import (
    get_earnings_calendar,
    get_company_profile,
    get_cash_position,
    get_income_statement,
    get_insider_transactions
)
from services.digest_chart_service import (
    calculate_key_levels,
    generate_continuation_chart,
    format_watchlist_text_summary
)

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(message)s')
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Main Orchestration
# ---------------------------------------------------------------------------

def run_report_for_date(
    target_date: str,
    dry_run: bool = False,
    save_watchlist: bool = True,
    custom_ticker: Optional[str] = None
) -> Optional[str]:
    """
    Run the complete nightly market digest workflow for target_date:
      1. Fetch Top 10 Extended Hours Gainers
      2. AI Continuation Evaluation -> Select & Rank Top 5 Picks
      3. Key Alert Levels Calculation & Candlestick Chart Generation
      4. Deep Technical / Fundamental Analysis on Top Picks
      5. Sync Top Picks to Database Watchlist
      6. Email Full Digest with Inline Charts
    """
    log.info(f"Starting daily analysis report for {target_date} (dry_run={dry_run}, ticker={custom_ticker})")

    # Mode A: Single ticker on-demand chart & levels
    if custom_ticker:
        ticker = normalize_ticker(custom_ticker)
        log.info(f"Generating on-demand chart and key levels for single ticker: {ticker}")
        key_levels = calculate_key_levels(ticker, target_date)
        chart_res = generate_continuation_chart(ticker, target_date, key_levels=key_levels)
        print("\n" + "=" * 60)
        print(f"📊 KEY ALERT LEVELS FOR {ticker} ({target_date})")
        print("=" * 60)
        print(f"• Current/Close: ${key_levels['close_price']:.2f}")
        print(f"• Breakout Trigger (HOD): ${key_levels['hod']:.2f}")
        print(f"• Pre-Market High: ${key_levels['pm_high']:.2f}")
        print(f"• Session VWAP: ${key_levels['vwap']:.2f}")
        print(f"• Support S1 (9 EMA/Base): ${key_levels['support_1']:.2f}")
        print(f"• Invalidation Stop Loss: ${key_levels['stop_loss']:.2f}")
        print(f"• 14-period ATR: ${key_levels['atr_14']:.2f} ({key_levels['atr_pct']}%)")
        print("\n🎯 Suggested Level Alerts:")
        for trig in key_levels.get("alert_triggers", []):
            print(f"  [{trig['label']}] @ ${trig['price']:.2f} -> {trig['action']}")
        print(f"\n🖼️ Chart Image Saved: {chart_res['filepath']}")
        print("=" * 60 + "\n")
        return chart_res['filepath']

    # Mode B: Full Nightly Market Digest
    # 1. Fetch Top 10 Gainers from DB
    gainers = fetch_top_gainers_from_db(target_date, limit=10)
    if not gainers:
        log.warning(f"No gainers found in database for {target_date}. Did ingest_gainers.py run?")
        return None

    log.info(f"Loaded {len(gainers)} top extended hours gainers for {target_date}")

    # 2. Top 10 Continuation & Catalyst Analysis (AI Evaluation)
    log.info("Generating Top 10 Continuation Report via LLM...")
    reflections = fetch_last_reflections(limit=3)
    continuation_md, _ = get_continuation_analysis(target_date, gainers, reflections=reflections)

    # 2a. Parse Top 5 Continuation Picks and persist to continuation_picks DB table
    top_picks = parse_and_save_top_picks(continuation_md, target_date, gainers)
    log.info(f"Identified {len(top_picks)} Top Continuation Candidates: {[p['ticker'] for p in top_picks]}")

    # 3. Calculate Key Levels & Generate Charts for Top 5 Continuation Picks
    chart_results = []
    picks_with_levels = []

    for idx, pick in enumerate(top_picks, start=1):
        t = pick['ticker']
        log.info(f"Computing key alert levels and chart for pick #{idx}: {t}")
        key_levels = calculate_key_levels(t, target_date, gainer_data=pick)
        chart_info = generate_continuation_chart(t, target_date, key_levels=key_levels, gainer_data=pick)
        chart_results.append(chart_info)

        enriched_pick = {
            **pick,
            "rank": idx,
            "key_levels": key_levels,
            "chart_path": chart_info["filepath"],
            "chart_filename": chart_info["filename"],
        }
        picks_with_levels.append(enriched_pick)

    # 4. Deep Technical / Fundamental Analysis on Top Continuation Picks
    log.info(f"Fetching deep technical/fundamental metrics for top continuation picks: {[p['ticker'] for p in top_picks]}")
    deep_data = enrich_deep_technicals(top_picks)
    log.info("Generating Deep Analysis Report via LLM...")
    deep_analysis_md, _ = get_deep_analysis_report(target_date, deep_data)

    # 5. Sync to Watchlist Database Table
    if save_watchlist:
        sync_picks_to_watchlist(picks_with_levels, target_date)

    # 6. Build Top 10 Gainers Markdown Table
    gainers_table_md = _build_gainers_table_md(gainers)

    # 6b. Build Top 5 Watchlist Key Levels Markdown Summary
    watchlist_summary_md = format_watchlist_text_summary(picks_with_levels)

    # Combine Full Markdown Report
    full_report_md = f"# 🌙 Nightly Market Digest & Continuation Watchlist — {target_date}\n\n"
    full_report_md += f"## 📊 Top 10 Extended Hours Gainers Review\n\n{gainers_table_md}\n\n---\n\n"
    full_report_md += f"{watchlist_summary_md}\n\n---\n\n"
    full_report_md += f"## 🚀 Top Continuation Picks Deep Dive\n\n{deep_analysis_md}\n\n---\n\n"
    full_report_md += f"## 📈 Full Continuation & Catalyst Analysis\n\n{continuation_md}"

    if dry_run:
        print("\n\n" + "=" * 60)
        print(full_report_md)
        print("=" * 60)
        print("\n🖼️ GENERATED CONTINUATION CHARTS:")
        for c in chart_results:
            print(f"  • {c['ticker']}: {c['filepath']}")
        print("=" * 60 + "\n")
        log.info("Dry run complete. No email sent.")
        return full_report_md

    # 7. Build HTML Email with Inline Embedded Charts & Send
    send_digest_email(
        target_date=target_date,
        markdown_content=full_report_md,
        gainers=gainers,
        picks_with_levels=picks_with_levels,
        deep_analysis_md=deep_analysis_md,
        continuation_md=continuation_md,
        chart_images=chart_results
    )

    return full_report_md


# ---------------------------------------------------------------------------
# Continuation Picks Parsing & Selection (Top 5)
# ---------------------------------------------------------------------------

def parse_and_save_top_picks(continuation_md: str, date_str: str, gainers: List[dict]) -> List[dict]:
    """
    Parse the Top Picks from continuation report markdown and persist up to 5 picks
    to the continuation_picks table. If LLM provides fewer than 5, falls back to ranking
    the highest quality remaining gainers.
    """
    import re
    gainer_map = {normalize_ticker(g['ticker']): g for g in gainers}
    parsed_tickers = []
    reasons_map = {}

    # Extract Top Picks section
    section_match = re.search(
        r'#+\s*🏆\s*Top Picks.*?\n(.*?)(?=\n#+|\Z)',
        continuation_md,
        re.DOTALL | re.IGNORECASE,
    )

    if section_match:
        section_text = section_match.group(1).strip()
        pick_pattern = re.findall(
            r'^\s*\d+\.\s+[\*\_]*([A-Z]{1,6})[\*\_]*\s*[-—:\s]\s*(.+)$',
            section_text,
            re.MULTILINE,
        )
        for ticker, reason in pick_pattern:
            t_norm = normalize_ticker(ticker)
            if t_norm in gainer_map and t_norm not in parsed_tickers:
                parsed_tickers.append(t_norm)
                reasons_map[t_norm] = reason.strip()

    # Fallback to ensure we have up to 5 top continuation candidates
    if len(parsed_tickers) < 5:
        # Score remaining gainers by continuation viability: low float (< 20M), high RVOL, high gain
        def _gainer_score(g: dict) -> float:
            score = 0.0
            ext_chg = float(g.get('extended_change_pct') or g.get('gap_pct') or 0.0)
            score += min(ext_chg, 100.0) * 0.5
            fl = float(g.get('float_shares') or 1e8)
            if fl < 5e6:
                score += 40.0
            elif fl < 20e6:
                score += 25.0
            elif fl < 50e6:
                score += 10.0
            rvol = float(g.get('rvol_15m') or 1.0)
            score += min(rvol * 5.0, 30.0)
            if g.get('news_fresh'):
                score += 20.0
            return score

        remaining = [g for g in gainers if normalize_ticker(g['ticker']) not in parsed_tickers]
        remaining.sort(key=_gainer_score, reverse=True)

        for g in remaining:
            t_norm = normalize_ticker(g['ticker'])
            if len(parsed_tickers) >= 5:
                break
            parsed_tickers.append(t_norm)
            reasons_map[t_norm] = f"Top momentum gainer (+{g.get('extended_change_pct', g.get('gap_pct'))}%, Float: {_fmt_float(g.get('float_shares'))}, RVOL: {g.get('rvol_15m', 1.0):.1f}x)"

    # Cap at top 5
    top_5_tickers = parsed_tickers[:5]
    top_5_picks = []
    now = datetime.now(timezone.utc).isoformat()

    with get_connection() as conn:
        for rank, ticker in enumerate(top_5_tickers, start=1):
            g = gainer_map.get(ticker, {"ticker": ticker})
            reason = reasons_map.get(ticker, "Top continuation pick from extended session")
            conn.execute(
                """
                INSERT INTO continuation_picks
                    (ticker, date, reason, gap_pct, float_shares, rvol_15m, sector, rank, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (ticker, date) DO UPDATE
                    SET reason = EXCLUDED.reason, rank = EXCLUDED.rank
                """,
                (
                    ticker, date_str, reason,
                    g.get('gap_pct'), g.get('float_shares'), g.get('rvol_15m'),
                    g.get('sector'), rank, now,
                )
            )
            top_5_picks.append({**g, 'rank': rank, 'reason': reason})
            log.info(f"Saved continuation pick #{rank}: {ticker} (reason: {reason[:60]}...)")

    return top_5_picks


# ---------------------------------------------------------------------------
# Database Queries & Watchlist Sync
# ---------------------------------------------------------------------------

def fetch_top_gainers_from_db(target_date: str, limit: int = 10) -> List[dict]:
    """Fetch the top gainers of the extended hours day from daily_gainers table."""
    query = """
        SELECT ticker, gap_pct, float_shares, rvol_15m, sector, market_cap,
               news_headline, news_fresh, close_price, open_price, prev_close,
               high_price, low_price, vwap, premarket_high, premarket_low,
               atr_14, sma_20, sma_50, cash, runway_months, dilution_risk,
               COALESCE(extended_change_pct, gap_pct, 0) AS extended_change_pct
        FROM daily_gainers
        WHERE date = %s
        ORDER BY COALESCE(extended_change_pct, gap_pct, 0) DESC
        LIMIT %s
    """
    with get_connection() as conn:
        rows = conn.execute(query, (target_date, limit)).fetchall()
    return [dict(r) for r in rows]


def sync_picks_to_watchlist(picks_with_levels: List[dict], target_date: str) -> int:
    """Save/update continuation picks with key levels into the watchlist table."""
    group_name = f"Continuation - {target_date}"
    synced = 0
    now = datetime.now(timezone.utc)
    try:
        with get_connection() as conn:
            # 1. Create or get group
            cur = conn.execute(
                """
                INSERT INTO watchlist_groups (name)
                VALUES (%s)
                ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name
                RETURNING id
                """,
                (group_name,)
            )
            row = cur.fetchone()
            group_id = row['id'] if row else None

            # 2. Insert/update picks
            for idx, p in enumerate(picks_with_levels, start=1):
                ticker = normalize_ticker(p['ticker'])
                lvl = p.get('key_levels', {})
                hod = lvl.get('hod', 0.0)
                vwap = lvl.get('vwap', 0.0)
                s1 = lvl.get('support_1', 0.0)
                stop = lvl.get('stop_loss', 0.0)
                notes = (
                    f"Continuation Rank #{idx} ({target_date})\n"
                    f"• Breakout / HOD: ${hod:.2f}\n"
                    f"• VWAP: ${vwap:.2f}\n"
                    f"• Support S1: ${s1:.2f}\n"
                    f"• Stop Loss: ${stop:.2f}\n"
                    f"• Thesis: {p.get('reason', '')}"
                )
                tags = json.dumps(["continuation-pick", f"rank-{idx}", target_date])
                sector = p.get('sector')

                conn.execute(
                    """
                    INSERT INTO watchlist (ticker, sector, notes, tags, group_id, added_at)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (group_id, ticker) WHERE group_id IS NOT NULL DO UPDATE
                        SET notes = EXCLUDED.notes,
                            tags = EXCLUDED.tags,
                            sector = COALESCE(EXCLUDED.sector, watchlist.sector)
                    """,
                    (ticker, sector, notes, tags, group_id, now)
                )
                synced += 1
        log.info(f"Synced {synced} continuation picks to watchlist group '{group_name}'")
    except Exception as e:
        log.warning(f"Failed to sync picks to watchlist: {e}")
    return synced


def fetch_last_reflections(limit: int = 3) -> List[dict]:
    query = """
        SELECT date, reflection_text, lessons_json
        FROM continuation_reflections
        ORDER BY date DESC
        LIMIT %s
    """
    try:
        with get_connection() as conn:
            rows = conn.execute(query, (limit,)).fetchall()
        return [dict(r) for r in rows]
    except Exception as e:
        log.warning(f"Could not fetch reflections: {e}")
        return []


# ---------------------------------------------------------------------------
# Deep Technical & Fundamental Enrichment
# ---------------------------------------------------------------------------

def enrich_deep_technicals(gainers: List[dict]) -> List[dict]:
    """Enrich the candidates with 6-month SMAs, RSI, and FMP/yfinance fundamentals."""
    enriched = []
    for g in gainers:
        ticker = g['ticker']
        try:
            t = yf.Ticker(ticker)
            info = t.info or {}

            # Fetch 6 months of daily data to calculate 20/50/200 SMA and RSI
            hist = t.history(period="6mo", interval="1d")

            sma_20 = "N/A"
            sma_50 = "N/A"
            sma_200 = "N/A"
            rsi_14 = "N/A"

            if len(hist) > 0:
                closes = hist['Close']
                if len(closes) >= 20:
                    sma_20 = round(closes.rolling(window=20).mean().iloc[-1], 2)
                if len(closes) >= 50:
                    sma_50 = round(closes.rolling(window=50).mean().iloc[-1], 2)
                if len(closes) >= 200:
                    sma_200 = round(closes.rolling(window=200).mean().iloc[-1], 2)

                if len(closes) >= 15:
                    delta = closes.diff()
                    gain = (delta.where(delta > 0, 0)).rolling(window=14).mean()
                    loss = (-delta.where(delta < 0, 0)).rolling(window=14).mean()
                    rs = gain / loss
                    rsi = 100 - (100 / (1 + rs))
                    rsi_14 = round(rsi.iloc[-1], 2)

            # Fetch FMP deep fundamentals
            profile = {}
            try:
                profile = get_company_profile(ticker)
            except Exception as e:
                log.warning(f"Failed to fetch FMP profile for {ticker}: {e}")

            earnings = {}
            try:
                earnings = get_earnings_calendar(ticker)
            except Exception as e:
                log.warning(f"Failed to fetch FMP earnings for {ticker}: {e}")

            cash = {}
            try:
                cash = get_cash_position(ticker)
            except Exception as e:
                log.warning(f"Failed to fetch FMP cash for {ticker}: {e}")

            income = []
            try:
                income = get_income_statement(ticker, quarters=1)
            except Exception as e:
                log.warning(f"Failed to fetch FMP income for {ticker}: {e}")

            insider = {}
            try:
                insider = get_insider_transactions(ticker, days_back=90)
            except Exception as e:
                log.warning(f"Failed to fetch FMP insider transactions for {ticker}: {e}")

            true_float = profile.get('float_shares')
            shares_out = profile.get('shares_outstanding')
            next_earnings = earnings.get('next_earnings_date')
            earnings_status = earnings.get('next_earnings_status')
            cash_val = cash.get('cash')
            net_income_val = income[0].get('net_income') if income else None
            insider_net = insider.get('net_shares')

            # YFinance fallbacks
            if true_float is None:
                true_float = info.get('floatShares')
            if shares_out is None:
                shares_out = info.get('sharesOutstanding')

            if not next_earnings or next_earnings == 'N/A':
                try:
                    calendar = t.calendar
                    if calendar and 'Earnings Date' in calendar:
                        dates = calendar['Earnings Date']
                        if isinstance(dates, list) and len(dates) > 0:
                            next_earnings = str(dates[0])
                            earnings_status = 'upcoming'
                        elif dates:
                            next_earnings = str(dates)
                            earnings_status = 'upcoming'
                except Exception:
                    pass

            if cash_val is None:
                try:
                    cash_val = _get_yf_quarterly_metric(t.quarterly_balance_sheet, [
                        'Cash Cash Equivalents And Short Term Investments',
                        'Cash And Cash Equivalents',
                        'Cash Financial'
                    ])
                except Exception:
                    pass

            if net_income_val is None:
                try:
                    net_income_val = _get_yf_quarterly_metric(t.quarterly_financials, [
                        'Net Income',
                        'Net Income Common Stockholders'
                    ])
                except Exception:
                    pass

            if insider_net is None:
                try:
                    insider_net = _get_yf_insider_net_shares(t, days_back=90)
                except Exception:
                    pass

            fmp_data = {
                'FMP True Float': format_large_number(true_float),
                'FMP Shares Out': format_large_number(shares_out),
                'Next Earnings Date': next_earnings if next_earnings else 'N/A',
                'Next Earnings Status': earnings_status if earnings_status else 'N/A',
                'Cash Position': format_large_number(cash_val),
                'Net Income (Latest Q)': format_large_number(net_income_val),
                'Insider Net Shares (90d)': insider_net if insider_net is not None else 'N/A'
            }

            ext_chg = g.get('extended_change_pct', g.get('gap_pct', 'N/A'))
            enriched.append({
                'ticker': ticker,
                'Current Price': f"${g.get('close_price', 'N/A')}",
                'Extended Change': f"+{ext_chg}%",
                'Gap': f"+{g.get('gap_pct', 'N/A')}%",
                'Sector': g.get('sector', 'N/A'),
                'Market Cap': format_large_number(g.get('market_cap')),
                'SMA 20': f"${sma_20}",
                'SMA 50': f"${sma_50}",
                'SMA 200': f"${sma_200}",
                'RSI (14)': rsi_14,
                'Recent Headline': g.get('news_headline', 'N/A'),
                'Fresh Catalyst?': 'Yes' if g.get('news_fresh') else 'No',
                **fmp_data
            })
        except Exception as e:
            log.warning(f"Failed to fetch deeper data for {ticker}: {e}")
            enriched.append({'ticker': ticker, 'Error': str(e)})

    return enriched


def _get_yf_quarterly_metric(df, keys: List[str]) -> Optional[float]:
    if df is None or df.empty:
        return None
    for k in keys:
        if k in df.index:
            row = df.loc[k]
            val = row.iloc[0] if hasattr(row, 'iloc') else row
            if pd.notna(val):
                return float(val)
    return None


def _get_yf_insider_net_shares(t, days_back: int = 90) -> Optional[int]:
    try:
        df = t.insider_transactions
        if df is None or df.empty:
            return None
        cutoff = pd.Timestamp.now() - pd.Timedelta(days=days_back)
        df['Start Date'] = pd.to_datetime(df['Start Date'])
        recent = df[df['Start Date'] >= cutoff]
        net_shares = 0
        found = False
        for idx, row in recent.iterrows():
            shares = row.get('Shares')
            text = str(row.get('Text') or '').lower()
            if not shares or pd.isna(shares):
                continue
            if 'purchase' in text or 'buy' in text:
                net_shares += int(shares)
                found = True
            elif 'sale' in text or 'sell' in text:
                net_shares -= int(shares)
                found = True
        return net_shares if found else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Formatting Helpers
# ---------------------------------------------------------------------------

def _fmt_float(shares: Any) -> str:
    if shares is None:
        return 'N/A'
    try:
        m = float(shares) / 1e6
        return f"{m:.1f}M"
    except (ValueError, TypeError):
        return 'N/A'


def format_large_number(num: Any) -> str:
    if num is None:
        return 'N/A'
    try:
        val = float(num)
        if abs(val) >= 1e9:
            return f"${val / 1e9:.2f}B" if val >= 0 else f"-${abs(val) / 1e9:.2f}B"
        elif abs(val) >= 1e6:
            return f"${val / 1e6:.2f}M" if val >= 0 else f"-${abs(val) / 1e6:.2f}M"
        return f"${val:,.0f}"
    except (ValueError, TypeError):
        return str(num)


def _build_gainers_table_md(gainers: List[dict]) -> str:
    lines = [
        "| Ticker | Price | Ext Gain % | Gap % | Float | RVOL | Sector | Catalyst / Headline |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for g in gainers:
        t = g['ticker']
        px = f"${g.get('close_price', 0):.2f}"
        ext = f"+{g.get('extended_change_pct', 0):.1f}%"
        gap = f"+{g.get('gap_pct', 0):.1f}%"
        fl = _fmt_float(g.get('float_shares'))
        rvol = f"{g.get('rvol_15m', 0):.1f}x"
        sec = g.get('sector', 'Unknown')
        news = (g.get('news_headline') or 'No news').replace('|', '-')[:50]
        if len(g.get('news_headline') or '') > 50:
            news += '...'
        lines.append(f"| **{t}** | {px} | **{ext}** | {gap} | {fl} | {rvol} | {sec} | {news} |")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# HTML Email Generation & Delivery
# ---------------------------------------------------------------------------

def send_digest_email(
    target_date: str,
    markdown_content: str,
    gainers: List[dict],
    picks_with_levels: List[dict],
    deep_analysis_md: str,
    continuation_md: str,
    chart_images: Optional[List[dict]] = None
) -> bool:
    """Send beautifully styled HTML email with inline CID-embedded chart images."""
    if not Config.SMTP_SERVER or not Config.SMTP_USER or not Config.NOTIFY_EMAIL:
        log.error("SMTP configuration is missing in config.py / .env. Cannot send email.")
        return False

    chart_images = chart_images or []

    # Build rich HTML template
    html_body = _build_rich_email_html(
        target_date=target_date,
        gainers=gainers,
        picks_with_levels=picks_with_levels,
        deep_analysis_md=deep_analysis_md,
        continuation_md=continuation_md,
    )

    # Use MIMEMultipart('related') for inline CID attachments
    msg_root = MIMEMultipart('related')
    msg_root['Subject'] = f"🌙 Nightly Digest — {target_date} | Top 10 Extended Gainers & Top 5 Continuation Watchlist"
    msg_root['From'] = Config.SMTP_USER
    msg_root['To'] = Config.NOTIFY_EMAIL

    # Alternative subpart containing plaintext + html
    msg_alternative = MIMEMultipart('alternative')
    msg_root.attach(msg_alternative)

    part_text = MIMEText(markdown_content, 'plain')
    part_html = MIMEText(html_body, 'html')
    msg_alternative.attach(part_text)
    msg_alternative.attach(part_html)

    # Attach chart image files with matching Content-ID
    for chart in chart_images:
        img_path = chart.get('filepath')
        ticker = chart.get('ticker')
        if img_path and os.path.exists(img_path):
            try:
                with open(img_path, 'rb') as f:
                    img_data = f.read()
                img_part = MIMEImage(img_data, name=os.path.basename(img_path))
                cid = f"chart_{ticker}"
                img_part.add_header('Content-ID', f'<{cid}>')
                img_part.add_header('Content-Disposition', f'inline; filename="{os.path.basename(img_path)}"')
                msg_root.attach(img_part)
                log.info(f"Attached chart image for {ticker} as inline CID <{cid}>")
            except Exception as e:
                log.warning(f"Failed to attach chart image for {ticker}: {e}")

    try:
        log.info(f"Connecting to SMTP server {Config.SMTP_SERVER}:{Config.SMTP_PORT}...")
        server = smtplib.SMTP(Config.SMTP_SERVER, Config.SMTP_PORT)
        server.starttls()
        if Config.SMTP_PASSWORD:
            server.login(Config.SMTP_USER, Config.SMTP_PASSWORD)

        server.sendmail(Config.SMTP_USER, Config.NOTIFY_EMAIL, msg_root.as_string())
        server.quit()
        log.info("Nightly digest email sent successfully!")
        return True
    except Exception as e:
        log.error(f"Failed to send email: {e}")
        return False


def _build_rich_email_html(
    target_date: str,
    gainers: List[dict],
    picks_with_levels: List[dict],
    deep_analysis_md: str,
    continuation_md: str,
) -> str:
    """Build a dark-mode styled HTML email with tables, badges, level alerts, and inline chart tags."""
    deep_html = markdown.markdown(deep_analysis_md, extensions=['tables', 'fenced_code'])
    continuation_html = markdown.markdown(continuation_md, extensions=['tables', 'fenced_code'])

    # Build Top 10 Gainers Table Rows
    gainers_rows_html = ""
    for g in gainers:
        t = g['ticker']
        px = f"${g.get('close_price', 0):.2f}"
        ext = f"+{g.get('extended_change_pct', 0):.1f}%"
        gap = f"+{g.get('gap_pct', 0):.1f}%"
        fl = _fmt_float(g.get('float_shares'))
        rvol = f"{g.get('rvol_15m', 0):.1f}x"
        sec = g.get('sector', 'Unknown')
        news = (g.get('news_headline') or 'No news')[:60]
        gainers_rows_html += f"""
        <tr style="border-bottom: 1px solid #1e293b;">
            <td style="padding: 10px; font-weight: bold; color: #38bdf8;">{t}</td>
            <td style="padding: 10px; color: #ffffff;">{px}</td>
            <td style="padding: 10px; font-weight: bold; color: #22c55e;">{ext}</td>
            <td style="padding: 10px; color: #94a3b8;">{gap}</td>
            <td style="padding: 10px; color: #cbd5e1;">{fl}</td>
            <td style="padding: 10px; color: #cbd5e1;">{rvol}</td>
            <td style="padding: 10px; color: #94a3b8;">{sec}</td>
            <td style="padding: 10px; font-size: 12px; color: #94a3b8;">{news}</td>
        </tr>
        """

    # Build Top 5 Continuation Picks Cards HTML
    picks_cards_html = ""
    for idx, p in enumerate(picks_with_levels, start=1):
        t = p['ticker']
        lvl = p.get('key_levels', {})
        reason = p.get('reason', '')
        px = lvl.get('close_price', p.get('close_price', 0.0))
        hod = lvl.get('hod', 0.0)
        pm_high = lvl.get('pm_high', 0.0)
        vwap = lvl.get('vwap', 0.0)
        s1 = lvl.get('support_1', 0.0)
        stop = lvl.get('stop_loss', 0.0)
        atr = lvl.get('atr_14', 0.0)
        fl = _fmt_float(p.get('float_shares'))
        rvol = f"{p.get('rvol_15m', 1):.1f}x"
        ext_chg = f"+{p.get('extended_change_pct', p.get('gap_pct', 0)):.1f}%"

        # Alert trigger bullet points
        alert_items_html = ""
        for trig in lvl.get('alert_triggers', []):
            alert_items_html += f"""
            <li style="margin-bottom: 6px;">
                <span style="color: #38bdf8; font-weight: bold;">{trig['label']}:</span>
                <strong style="color: #ffffff;">${trig['price']:.2f}</strong> —
                <span style="color: #cbd5e1;">{trig['action']}</span>
            </li>
            """

        picks_cards_html += f"""
        <div style="background-color: #0f172a; border: 1px solid #1e293b; border-radius: 10px; padding: 20px; margin-bottom: 25px;">
            <div style="display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #1e293b; padding-bottom: 12px; margin-bottom: 15px;">
                <div>
                    <span style="background-color: #2563eb; color: #ffffff; padding: 4px 10px; border-radius: 6px; font-size: 13px; font-weight: bold; margin-right: 8px;">PICK #{idx}</span>
                    <span style="font-size: 22px; font-weight: bold; color: #38bdf8;">{t}</span>
                    <span style="font-size: 15px; color: #22c55e; font-weight: bold; margin-left: 10px;">{ext_chg}</span>
                </div>
                <div style="font-size: 13px; color: #94a3b8;">
                    Float: <strong style="color: #ffffff;">{fl}</strong> | RVOL: <strong style="color: #ffffff;">{rvol}</strong> | Sector: <strong style="color: #ffffff;">{p.get('sector', 'N/A')}</strong>
                </div>
            </div>

            <p style="color: #e2e8f0; font-size: 14px; line-height: 1.5; margin-bottom: 15px;">
                <strong>🎯 Continuation Thesis:</strong> {reason}
            </p>

            <!-- Key Levels Table -->
            <table style="width: 100%; border-collapse: collapse; background-color: #020617; border-radius: 8px; overflow: hidden; margin-bottom: 15px; font-size: 13px;">
                <thead>
                    <tr style="background-color: #1e293b; color: #94a3b8; text-align: left;">
                        <th style="padding: 8px 12px;">Last Price</th>
                        <th style="padding: 8px 12px; color: #ef4444;">Breakout (HOD)</th>
                        <th style="padding: 8px 12px; color: #f97316;">PM High</th>
                        <th style="padding: 8px 12px; color: #eab308;">Session VWAP</th>
                        <th style="padding: 8px 12px; color: #22c55e;">Support (S1)</th>
                        <th style="padding: 8px 12px; color: #dc2626;">Stop Loss</th>
                        <th style="padding: 8px 12px; color: #a855f7;">ATR (14)</th>
                    </tr>
                </thead>
                <tbody>
                    <tr style="color: #ffffff;">
                        <td style="padding: 10px 12px; font-weight: bold;">${px:.2f}</td>
                        <td style="padding: 10px 12px; font-weight: bold; color: #ef4444;">${hod:.2f}</td>
                        <td style="padding: 10px 12px;">${pm_high:.2f}</td>
                        <td style="padding: 10px 12px; font-weight: bold; color: #eab308;">${vwap:.2f}</td>
                        <td style="padding: 10px 12px; font-weight: bold; color: #22c55e;">${s1:.2f}</td>
                        <td style="padding: 10px 12px; color: #dc2626;">${stop:.2f}</td>
                        <td style="padding: 10px 12px;">${atr:.2f}</td>
                    </tr>
                </tbody>
            </table>

            <!-- Recommended Level Alerts -->
            <div style="background-color: #1e293b; border-radius: 8px; padding: 12px; margin-bottom: 15px;">
                <div style="font-size: 13px; font-weight: bold; color: #f1f5f9; margin-bottom: 8px;">🔔 Recommended Level Alert Setups:</div>
                <ul style="margin: 0; padding-left: 20px; font-size: 13px;">
                    {alert_items_html}
                </ul>
            </div>

            <!-- Inline Candlestick Chart Image -->
            <div style="text-align: center; margin-top: 15px;">
                <img src="cid:chart_{t}" alt="{t} Candlestick Chart" style="max-width: 100%; width: 680px; height: auto; border-radius: 8px; border: 1px solid #334155;" />
            </div>
        </div>
        """

    return f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <style>
            body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #020617; color: #f8fafc; margin: 0; padding: 20px; }}
            .container {{ max-width: 800px; margin: 0 auto; background-color: #0b1329; border: 1px solid #1e293b; border-radius: 12px; padding: 25px; }}
            h1, h2, h3 {{ color: #f8fafc; margin-top: 0; }}
            table {{ width: 100%; border-collapse: collapse; margin-bottom: 20px; }}
            th, td {{ padding: 8px 12px; }}
            th {{ background-color: #1e293b; color: #94a3b8; text-align: left; font-size: 13px; }}
            a {{ color: #38bdf8; text-decoration: none; }}
        </style>
    </head>
    <body>
        <div class="container">
            <div style="border-bottom: 2px solid #2563eb; padding-bottom: 15px; margin-bottom: 25px;">
                <h1 style="font-size: 24px; margin-bottom: 5px; color: #ffffff;">🌙 Nightly Market Digest & Continuation Watchlist</h1>
                <div style="color: #94a3b8; font-size: 14px;">Date: <strong style="color: #38bdf8;">{target_date}</strong> | Automated Research Engine</div>
            </div>

            <!-- Top 10 Extended Gainers Review -->
            <h2 style="font-size: 18px; color: #38bdf8; border-bottom: 1px solid #1e293b; padding-bottom: 8px; margin-top: 20px;">
                📊 Top 10 Extended Hours Gainers Review
            </h2>
            <div style="overflow-x: auto; margin-bottom: 30px;">
                <table style="font-size: 13px;">
                    <thead>
                        <tr>
                            <th>Ticker</th>
                            <th>Price</th>
                            <th>Ext Gain</th>
                            <th>Gap</th>
                            <th>Float</th>
                            <th>RVOL</th>
                            <th>Sector</th>
                            <th>Catalyst / Headline</th>
                        </tr>
                    </thead>
                    <tbody>
                        {gainers_rows_html}
                    </tbody>
                </table>
            </div>

            <!-- Top 5 Continuation Watchlist & Key Alert Levels -->
            <h2 style="font-size: 18px; color: #38bdf8; border-bottom: 1px solid #1e293b; padding-bottom: 8px; margin-top: 30px;">
                🏆 Top 5 Continuation Watchlist & Key Alert Levels
            </h2>
            <p style="color: #94a3b8; font-size: 13px; margin-bottom: 20px;">
                AI evaluation of catalyst durability, float structure, and relative volume. Charts plotted with 9/21 EMA ribbon, VWAP, and key horizontal alert triggers.
            </p>

            {picks_cards_html}

            <!-- Deep Dive Technical & Fundamental Analysis -->
            <div style="margin-top: 35px; border-top: 1px solid #1e293b; padding-top: 20px;">
                <h2 style="font-size: 18px; color: #38bdf8; margin-bottom: 15px;">🔬 Deep Technical & Fundamental Analysis</h2>
                <div style="background-color: #0f172a; border-radius: 8px; padding: 20px; border: 1px solid #1e293b; font-size: 14px; line-height: 1.6; color: #cbd5e1;">
                    {deep_html}
                </div>
            </div>

            <!-- Continuation Overview -->
            <div style="margin-top: 35px; border-top: 1px solid #1e293b; padding-top: 20px;">
                <h2 style="font-size: 18px; color: #38bdf8; margin-bottom: 15px;">📈 Full Continuation & Catalyst Overview</h2>
                <div style="background-color: #0f172a; border-radius: 8px; padding: 20px; border: 1px solid #1e293b; font-size: 14px; line-height: 1.6; color: #cbd5e1;">
                    {continuation_html}
                </div>
            </div>

            <!-- Footer -->
            <div style="border-top: 1px solid #1e293b; margin-top: 35px; padding-top: 15px; font-size: 12px; color: #64748b; text-align: center;">
                Generated by Homma Research Nightly Digest Engine • {target_date}
            </div>
        </div>
    </body>
    </html>
    """


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def main():
    eastern = EASTERN_TZ
    default_date = datetime.now(eastern).strftime('%Y-%m-%d')

    parser = argparse.ArgumentParser(description='Generate and email deep daily analysis report with continuation charts')
    parser.add_argument('--date', default=default_date, help='YYYY-MM-DD target trading date')
    parser.add_argument('--dry-run', action='store_true', help='Print report and charts locally instead of emailing')
    parser.add_argument('--ticker', default=None, help='Generate chart and key levels for a single symbol on demand')
    parser.add_argument('--no-save-watchlist', action='store_true', help='Skip saving picks to the database watchlist table')
    args = parser.parse_args()

    run_report_for_date(
        target_date=args.date,
        dry_run=args.dry_run,
        save_watchlist=not args.no_save_watchlist,
        custom_ticker=args.ticker,
    )


if __name__ == '__main__':
    main()

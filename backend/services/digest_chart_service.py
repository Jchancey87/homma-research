"""
backend/services/digest_chart_service.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Deep module for generating continuation candlestick charts with key levels overlay,
computing actionable support/resistance price levels for next-day level alerts,
and producing formatted watchlist outputs.

Public surface:
    - fetch_intraday_candles(ticker, date_str, interval="5m") -> pd.DataFrame
    - calculate_key_levels(ticker, date_str, df, gainer_data=None) -> dict
    - generate_continuation_chart(ticker, date_str, df=None, key_levels=None, gainer_data=None, storage_dir=None) -> dict
    - format_watchlist_text_summary(picks_with_levels) -> str
"""
from __future__ import annotations

import os
import logging
from datetime import datetime, date as date_cls, timedelta
from typing import Dict, List, Optional, Tuple, Any

import matplotlib
matplotlib.use("Agg")  # Force non-interactive backend for headless chart rendering
import matplotlib.pyplot as plt
import mplfinance as mpf
import numpy as np
import pandas as pd
import yfinance as yf

from config import Config
from validation import EASTERN_TZ, normalize_ticker

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 1. Candle Data Fetching
# ---------------------------------------------------------------------------

def fetch_intraday_candles(
    ticker: str,
    date_str: str,
    interval: str = "5m",
    days_back: int = 5,
) -> pd.DataFrame:
    """
    Fetch intraday OHLCV candles (including extended hours) for a symbol around date_str.
    Falls back across yfinance 5m/1m intervals.

    Returns DataFrame with columns: ['open', 'high', 'low', 'close', 'volume']
    indexed by DatetimeIndex (in US/Eastern timezone).
    """
    ticker = normalize_ticker(ticker)
    df = pd.DataFrame()

    try:
        period_str = f"{max(days_back, 5)}d"
        raw_df = yf.download(
            ticker,
            period=period_str,
            interval=interval,
            prepost=True,
            progress=False,
            auto_adjust=False,
        )

        if raw_df is not None and not raw_df.empty:
            if isinstance(raw_df.columns, pd.MultiIndex):
                raw_df.columns = raw_df.columns.get_level_values(0)

            df = raw_df.rename(
                columns={
                    "Open": "open",
                    "High": "high",
                    "Low": "low",
                    "Close": "close",
                    "Volume": "volume",
                    "Adj Close": "adj_close",
                }
            )

            for col in ["open", "high", "low", "close", "volume"]:
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce")

            df = df.dropna(subset=["open", "high", "low", "close"])

            if df.index.tz is None:
                df.index = df.index.tz_localize("UTC").tz_convert(EASTERN_TZ)
            else:
                df.index = df.index.tz_convert(EASTERN_TZ)

    except Exception as e:
        log.warning(f"yfinance fetch failed for {ticker} ({interval}): {e}")

    # Fallback to 1m if 5m is empty or has < 20 bars
    if df.empty or len(df) < 20:
        try:
            raw_df_1m = yf.download(
                ticker,
                period="2d",
                interval="1m",
                prepost=True,
                progress=False,
                auto_adjust=False,
            )
            if raw_df_1m is not None and not raw_df_1m.empty:
                if isinstance(raw_df_1m.columns, pd.MultiIndex):
                    raw_df_1m.columns = raw_df_1m.columns.get_level_values(0)
                df_1m = raw_df_1m.rename(
                    columns={
                        "Open": "open",
                        "High": "high",
                        "Low": "low",
                        "Close": "close",
                        "Volume": "volume",
                    }
                )
                for col in ["open", "high", "low", "close", "volume"]:
                    if col in df_1m.columns:
                        df_1m[col] = pd.to_numeric(df_1m[col], errors="coerce")
                df_1m = df_1m.dropna(subset=["open", "high", "low", "close"])
                if df_1m.index.tz is None:
                    df_1m.index = df_1m.index.tz_localize("UTC").tz_convert(EASTERN_TZ)
                else:
                    df_1m.index = df_1m.index.tz_convert(EASTERN_TZ)

                resampled = df_1m.resample("5min").agg(
                    {
                        "open": "first",
                        "high": "max",
                        "low": "min",
                        "close": "last",
                        "volume": "sum",
                    }
                ).dropna(subset=["open", "high", "low", "close"])

                if not resampled.empty:
                    df = resampled
        except Exception as e:
            log.warning(f"yfinance 1m fallback failed for {ticker}: {e}")

    return df


# ---------------------------------------------------------------------------
# 2. Key Levels & Alert Triggers Computation
# ---------------------------------------------------------------------------

def calculate_key_levels(
    ticker: str,
    date_str: str,
    df: Optional[pd.DataFrame] = None,
    gainer_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Compute actionable key technical price levels for a ticker on date_str:
      - Breakout Trigger Level (HOD / Extended Hours High)
      - Pre-Market High (PM High)
      - Session VWAP
      - Support S1 (Primary Support / 9 EMA / Consolidation base)
      - Support S2 (Secondary Support / VWAP or 21 EMA / Prior Day High)
      - Resistance R1 (Overhead Resistance)
      - Resistance R2 (Secondary Overhead Target)
      - Invalidation / Stop Loss Level (Session LOD / Key Support Failure)
      - ATR-14 (Volatility Range)
      - Suggested Next-Day Alert Triggers list
    """
    ticker = normalize_ticker(ticker)
    g = gainer_data or {}

    # Fetch candles if not supplied
    if df is None or df.empty:
        df = fetch_intraday_candles(ticker, date_str, interval="5m")

    # Initial fallbacks from gainer record
    close_px = float(g.get("close_price") or 0.0)
    prev_close = float(g.get("prev_close") or 0.0)
    high_px = float(g.get("high_price") or close_px or 0.0)
    low_px = float(g.get("low_price") or close_px * 0.9 or 0.0)
    pm_high = float(g.get("premarket_high") or 0.0)
    vwap_val = float(g.get("vwap") or 0.0)
    atr_val = float(g.get("atr_14") or 0.0)

    # Compute high-fidelity metrics from candle data
    if df is not None and not df.empty:
        # Check target date session
        try:
            target_dt = datetime.strptime(date_str, "%Y-%m-%d").date()
            today_mask = df.index.date == target_dt
            if today_mask.any():
                df_today = df[today_mask]
            else:
                # If target date has no candles yet, use latest date in df
                latest_dt = df.index.date[-1]
                df_today = df[df.index.date == latest_dt]
        except Exception:
            df_today = df

        if not df_today.empty:
            high_px = float(df_today["high"].max())
            low_px = float(df_today["low"].min())
            close_px = float(df_today["close"].iloc[-1])

            # Pre-market high (bars between 04:00 and 09:29 ET)
            pm_bars = df_today.between_time("04:00", "09:29")
            if not pm_bars.empty and pm_high <= 0:
                pm_high = float(pm_bars["high"].max())

            # Session VWAP
            total_vol = df_today["volume"].sum()
            if total_vol > 0:
                typical_price = (df_today["high"] + df_today["low"] + df_today["close"]) / 3.0
                vwap_val = float((typical_price * df_today["volume"]).sum() / total_vol)

            # Prior session close if multi-day
            unique_dates = sorted(list(set(df.index.date)))
            if len(unique_dates) >= 2:
                prev_date = unique_dates[-2]
                prev_bars = df[df.index.date == prev_date]
                if not prev_bars.empty and prev_close <= 0:
                    prev_close = float(prev_bars["close"].iloc[-1])

        # 9 EMA and 21 EMA from full series
        if len(df) >= 9:
            ema_9 = float(df["close"].ewm(span=9, adjust=False).mean().iloc[-1])
        else:
            ema_9 = close_px

        if len(df) >= 21:
            ema_21 = float(df["close"].ewm(span=21, adjust=False).mean().iloc[-1])
        else:
            ema_21 = close_px

        # ATR 14
        if len(df) >= 14:
            tr1 = df["high"] - df["low"]
            tr2 = (df["high"] - df["close"].shift(1)).abs()
            tr3 = (df["low"] - df["close"].shift(1)).abs()
            tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
            atr_series = tr.ewm(span=14, adjust=False).mean()
            atr_val = float(atr_series.iloc[-1])
    else:
        ema_9 = close_px * 0.98
        ema_21 = close_px * 0.95
        if atr_val <= 0 and close_px > 0:
            atr_val = close_px * 0.08

    if vwap_val <= 0:
        vwap_val = round((high_px + low_px + close_px) / 3.0, 2)
    if pm_high <= 0:
        pm_high = high_px
    if prev_close <= 0 and close_px > 0:
        prev_close = round(close_px / 1.20, 2)

    # Key Support levels
    potential_supports = []
    if ema_9 < close_px:
        potential_supports.append(ema_9)
    if vwap_val < close_px:
        potential_supports.append(vwap_val)
    if ema_21 < close_px:
        potential_supports.append(ema_21)
    potential_supports.append(low_px)

    potential_supports = sorted(set([round(s, 2) for s in potential_supports if s > 0]), reverse=True)
    support_1 = potential_supports[0] if potential_supports else round(close_px * 0.95, 2)
    support_2 = potential_supports[1] if len(potential_supports) > 1 else round(low_px, 2)

    # Key Resistance levels
    resistance_1 = round(max(high_px, pm_high), 2)
    resistance_2 = round(resistance_1 + max(0.50, atr_val * 0.75), 2)

    # Invalidation Stop Level
    stop_loss = round(max(0.01, support_1 - max(0.05, atr_val * 0.25)), 2)
    breakout_trigger = round(resistance_1 + 0.02, 2)

    alert_triggers = [
        {
            "label": "🚀 Breakout Alert (HOD / Resistance)",
            "price": resistance_1,
            "action": f"Alert when price crosses above ${resistance_1:.2f} with volume surge for continuation run.",
        },
        {
            "label": "⚖️ VWAP Support / Reclaim Alert",
            "price": round(vwap_val, 2),
            "action": f"Alert when price pulls back to or reclaims VWAP (${vwap_val:.2f}) for low-risk dip entry.",
        },
        {
            "label": "🛡️ Key Support Test (S1)",
            "price": round(support_1, 2),
            "action": f"Alert if price tests primary support at ${support_1:.2f} (9 EMA / consolidation shelf).",
        },
        {
            "label": "🛑 Invalidation / Risk Cut",
            "price": round(stop_loss, 2),
            "action": f"Stop loss / trend invalidation trigger if price breaks below ${stop_loss:.2f}.",
        },
    ]

    return {
        "ticker": ticker,
        "date": date_str,
        "close_price": round(close_px, 2),
        "prev_close": round(prev_close, 2),
        "hod": round(high_px, 2),
        "lod": round(low_px, 2),
        "pm_high": round(pm_high, 2),
        "vwap": round(vwap_val, 2),
        "ema_9": round(ema_9, 2),
        "ema_21": round(ema_21, 2),
        "atr_14": round(atr_val, 2),
        "atr_pct": round((atr_val / close_px) * 100, 1) if close_px > 0 else 0.0,
        "support_1": round(support_1, 2),
        "support_2": round(support_2, 2),
        "resistance_1": round(resistance_1, 2),
        "resistance_2": round(resistance_2, 2),
        "breakout_trigger": round(breakout_trigger, 2),
        "stop_loss": round(stop_loss, 2),
        "alert_triggers": alert_triggers,
    }


# ---------------------------------------------------------------------------
# 3. Chart Generation (Candlesticks + Indicators + Level Lines)
# ---------------------------------------------------------------------------

def generate_continuation_chart(
    ticker: str,
    date_str: str,
    df: Optional[pd.DataFrame] = None,
    key_levels: Optional[Dict[str, Any]] = None,
    gainer_data: Optional[Dict[str, Any]] = None,
    storage_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Generate a high-density, multi-panel candlestick chart for the ticker:
      - Panel 0: Candlestick + 9 EMA + 21 EMA + VWAP + Horizontal S/R Alert Level Lines
      - Panel 1: Volume + 20-period Volume MA
      - Panel 2: RVOL & Trend Strength (ADX)
      - Panel 3: ATR-14 Volatility
    Saves image to storage_dir and returns metadata with image filepath.
    """
    ticker = normalize_ticker(ticker)
    g = gainer_data or {}

    # 1. Fetch candles if not supplied
    if df is None or df.empty:
        df = fetch_intraday_candles(ticker, date_str, interval="5m")

    # 2. Compute key levels if not supplied
    if key_levels is None:
        key_levels = calculate_key_levels(ticker, date_str, df, gainer_data=g)

    # Ensure storage directory exists
    if not storage_dir:
        storage_dir = Config.STORAGE_PATH
    os.makedirs(storage_dir, exist_ok=True)

    filename = f"{ticker}_Continuation_{date_str}.png"
    filepath = os.path.join(storage_dir, filename)

    # If df is empty after fetch, generate a clean fallback card
    if df.empty or len(df) < 10:
        log.warning(f"Generating synthetic key levels chart for {ticker} (insufficient raw candles)")
        _generate_fallback_chart(ticker, date_str, key_levels, g, filepath)
        return {
            "ticker": ticker,
            "date": date_str,
            "filepath": filepath,
            "filename": filename,
            "key_levels": key_levels,
        }

    # Prepare DataFrame for mplfinance
    df_mpf = df.copy()
    df_mpf = df_mpf.rename(
        columns={
            "open": "Open",
            "high": "High",
            "low": "Low",
            "close": "Close",
            "volume": "Volume",
        }
    )

    if len(df_mpf) > 120:
        df_mpf = df_mpf.iloc[-120:].copy()

    # Calculate EMAs
    df_mpf["EMA_9"] = df_mpf["Close"].ewm(span=9, adjust=False).mean()
    df_mpf["EMA_21"] = df_mpf["Close"].ewm(span=21, adjust=False).mean()

    # Calculate Intraday VWAP series
    typical_price = (df_mpf["High"] + df_mpf["Low"] + df_mpf["Close"]) / 3.0
    cum_vol = df_mpf["Volume"].cumsum()
    cum_pv = (typical_price * df_mpf["Volume"]).cumsum()
    df_mpf["VWAP"] = np.where(cum_vol > 0, cum_pv / cum_vol, df_mpf["Close"])

    # Volume SMA 20
    df_mpf["Vol_SMA20"] = df_mpf["Volume"].rolling(window=20, min_periods=1).mean()

    # RVOL overlay
    df_mpf["RVOL"] = np.where(df_mpf["Vol_SMA20"] > 0, df_mpf["Volume"] / df_mpf["Vol_SMA20"], 1.0)

    # ATR (14)
    tr1 = df_mpf["High"] - df_mpf["Low"]
    tr2 = (df_mpf["High"] - df_mpf["Close"].shift(1)).abs()
    tr3 = (df_mpf["Low"] - df_mpf["Close"].shift(1)).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    df_mpf["ATR"] = tr.ewm(span=14, adjust=False).mean().bfill().fillna(0.10)

    # Clean NaNs
    df_mpf = df_mpf.bfill().ffill()

    # Build Addplots
    apds = []
    apds.append(mpf.make_addplot(df_mpf["EMA_9"], color="#00ffff", width=1.2, panel=0))
    apds.append(mpf.make_addplot(df_mpf["EMA_21"], color="#3b82f6", width=1.2, panel=0))
    apds.append(mpf.make_addplot(df_mpf["VWAP"], color="#eab308", linestyle="--", width=1.5, panel=0))
    apds.append(mpf.make_addplot(df_mpf["Vol_SMA20"], color="#94a3b8", width=1.0, panel=1))
    apds.append(mpf.make_addplot(df_mpf["RVOL"], color="#a855f7", width=1.2, panel=2, ylabel="RVOL (x)"))
    apds.append(mpf.make_addplot(df_mpf["ATR"], color="#f59e0b", width=1.2, panel=3, ylabel="ATR ($)"))

    # Level lines for Panel 0
    hod_lvl = key_levels["hod"]
    s1_lvl = key_levels["support_1"]
    prev_c_lvl = key_levels["prev_close"]
    vwap_lvl = key_levels["vwap"]

    hlines_prices = [hod_lvl, s1_lvl, prev_c_lvl]
    hlines_colors = ["#ef4444", "#22c55e", "#64748b"]
    hlines_styles = ["-.", "--", ":"]

    hlines_dict = dict(
        hlines=hlines_prices,
        colors=hlines_colors,
        linestyle=hlines_styles,
        linewidths=[1.3, 1.3, 1.0],
    )

    custom_style = mpf.make_mpf_style(
        base_mpf_style="nightclouds",
        facecolor="#0f172a",
        edgecolor="#1e293b",
        figcolor="#020617",
        gridcolor="#1e293b",
        gridstyle="--",
        marketcolors=mpf.make_marketcolors(
            up="#22c55e",
            down="#ef4444",
            edge="inherit",
            wick="inherit",
            volume={"up": "#15803d", "down": "#b91c1c"},
        ),
        rc={
            "axes.labelcolor": "#cbd5e1",
            "xtick.color": "#94a3b8",
            "ytick.color": "#94a3b8",
            "font.size": 9,
        },
    )

    float_str = f"{g.get('float_shares', 0) / 1e6:.1f}M" if g.get("float_shares") else "N/A"
    rvol_str = f"{g.get('rvol_15m', 0):.1f}x" if g.get("rvol_15m") else "N/A"
    ext_chg = g.get("extended_change_pct", g.get("gap_pct", 0.0))
    title_text = (
        f"{ticker} — Continuation Watchlist ({date_str})\n"
        f"Gain: +{ext_chg}% | Float: {float_str} | RVOL: {rvol_str} | "
        f"HOD: ${hod_lvl:.2f} | VWAP: ${vwap_lvl:.2f} | S1: ${s1_lvl:.2f}"
    )

    try:
        mpf.plot(
            df_mpf,
            type="candle",
            volume=True,
            addplot=apds,
            hlines=hlines_dict,
            style=custom_style,
            title=title_text,
            panel_ratios=(5, 2, 2, 2),
            figratio=(16, 10),
            figscale=1.4,
            savefig=filepath,
            tight_layout=True,
            warn_too_much_data=10000,
        )
        log.info(f"Generated continuation chart for {ticker} -> {filepath}")
    except Exception as e:
        log.error(f"Error rendering mplfinance chart for {ticker}: {e}")
        _generate_fallback_chart(ticker, date_str, key_levels, g, filepath)

    return {
        "ticker": ticker,
        "date": date_str,
        "filepath": filepath,
        "filename": filename,
        "key_levels": key_levels,
    }


def _generate_fallback_chart(
    ticker: str,
    date_str: str,
    key_levels: Dict[str, Any],
    gainer: Dict[str, Any],
    filepath: str,
) -> None:
    """Generate a clean visual card showing key alert levels when candles are unavailable."""
    fig, ax = plt.subplots(figsize=(10, 6), facecolor="#020617")
    ax.set_facecolor("#0f172a")

    ax.set_xticks([])
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_color("#334155")

    ext_chg = gainer.get("extended_change_pct", gainer.get("gap_pct", 0.0))
    ax.text(
        0.05, 0.90,
        f"{ticker} — Key Alert Levels Watchlist ({date_str})",
        fontsize=16, fontweight="bold", color="#38bdf8"
    )
    ax.text(
        0.05, 0.83,
        f"Extended Gain: +{ext_chg}% | Float: {gainer.get('float_shares', 0)/1e6:.1f}M | RVOL: {gainer.get('rvol_15m', 1):.1f}x",
        fontsize=11, color="#94a3b8"
    )

    levels_data = [
        ("🚀 Breakout Trigger (HOD)", f"${key_levels['hod']:.2f}", "#ef4444", "Overhead Breakout Trigger"),
        ("📈 Pre-Market High", f"${key_levels['pm_high']:.2f}", "#f97316", "Pre-market Resistance"),
        ("⚖️ Session VWAP", f"${key_levels['vwap']:.2f}", "#eab308", "Intraday Support & Reclaim"),
        ("🛡️ Primary Support (S1)", f"${key_levels['support_1']:.2f}", "#22c55e", "9 EMA / Base Shelf"),
        ("🛑 Invalidation Stop", f"${key_levels['stop_loss']:.2f}", "#dc2626", "Risk Cut / Exit Level"),
        ("📏 14-period ATR", f"${key_levels['atr_14']:.2f} ({key_levels['atr_pct']}%)", "#a855f7", "Expected Daily Volatility"),
    ]

    y_pos = 0.70
    for label, val, color, desc in levels_data:
        ax.text(0.08, y_pos, label, fontsize=12, fontweight="bold", color=color)
        ax.text(0.48, y_pos, val, fontsize=12, fontweight="bold", color="#ffffff")
        ax.text(0.68, y_pos, desc, fontsize=10, color="#94a3b8")
        y_pos -= 0.09

    ax.text(
        0.05, 0.08,
        "📌 Homma Research Nightly Digest | Set level alerts at HOD breakout and VWAP pullback before tomorrow's open.",
        fontsize=9, style="italic", color="#64748b"
    )

    plt.tight_layout()
    plt.savefig(filepath, dpi=120, facecolor=fig.get_facecolor(), edgecolor="none")
    plt.close(fig)


# ---------------------------------------------------------------------------
# 4. Watchlist Output Formatter
# ---------------------------------------------------------------------------

def format_watchlist_text_summary(picks_with_levels: List[Dict[str, Any]]) -> str:
    """Format the Top 5 Continuation Picks and Key Alert Levels into an actionable Markdown table."""
    if not picks_with_levels:
        return "No continuation picks generated."

    lines = []
    lines.append("## 📋 Top 5 Continuation Watchlist & Key Alert Levels\n")
    lines.append("| Rank | Ticker | Price | Breakout (HOD) | VWAP | Support (S1) | Invalidation | ATR (14) |")
    lines.append("| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |")

    for idx, p in enumerate(picks_with_levels, start=1):
        ticker = p["ticker"]
        lvl = p.get("key_levels", {})
        price = lvl.get("close_price", p.get("close_price", 0.0))
        hod = lvl.get("hod", 0.0)
        vwap = lvl.get("vwap", 0.0)
        s1 = lvl.get("support_1", 0.0)
        stop = lvl.get("stop_loss", 0.0)
        atr = lvl.get("atr_14", 0.0)

        lines.append(
            f"| #{idx} | **{ticker}** | ${price:.2f} | **${hod:.2f}** | ${vwap:.2f} | ${s1:.2f} | ${stop:.2f} | ${atr:.2f} |"
        )

    lines.append("\n### 🎯 Recommended Level Alert Setups for Tomorrow:")
    for idx, p in enumerate(picks_with_levels, start=1):
        ticker = p["ticker"]
        lvl = p.get("key_levels", {})
        lines.append(f"\n**#{idx}. {ticker}** (Rating: {p.get('rating', '🟢 HIGH')})")
        lines.append(f"- **Thesis**: {p.get('reason', 'Strong momentum continuation candidate')}")
        for trig in lvl.get("alert_triggers", []):
            lines.append(f"  - {trig['label']}: **${trig['price']:.2f}** — {trig['action']}")

    return "\n".join(lines)

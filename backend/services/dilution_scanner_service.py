"""
backend/services/dilution_scanner_service.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Automated Pre-Market PIPE & SEC Dilution Scanner.

Scans top pre-market / intraday gappers (top 20 by default) for:
  1. Recent 8-K Private Placements (PIPEs) via `pipe_service.detect_pipe_filing`
     — automatically populating the `pipe_filings` table.
  2. Active S-3 / S-1 shelf registrations & 424B5 ATM prospectuses via
     `risk_service._get_sec_dilution_filings`.
  3. Toxic convertible / variable-rate warrant language via
     `risk_service._get_sec_toxic_search`.

Caches compact per-ticker dilution badges in Redis (`dilution:badge:{TICKER}`,
TTL 6h) so the live screener can attach red dilution warnings in O(1) without
blocking on SEC EDGAR network calls.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from services.redis_cache import get_json, set_json
from validation import EASTERN_TZ, normalize_ticker

log = logging.getLogger(__name__)

DILUTION_BADGE_PREFIX = "dilution:badge:"
DILUTION_BADGE_TTL = 6 * 60 * 60  # 6 hours

_SHELF_ATM_FORMS = {"S-3", "S-3/A", "S-3ASR", "424B5", "424B3", "424B4", "F-3", "S-1"}


def classify_dilution_badge(
    ticker: str,
    pipe_res: Optional[dict],
    sec_filings: Optional[List[dict]],
    toxic_hits: Optional[List[dict]],
) -> dict:
    """Pure classifier producing a compact dilution badge payload for a ticker."""
    flags: List[str] = []
    severity = "NONE"
    primary_label = ""
    filing_date: Optional[str] = None
    filing_url: Optional[str] = None

    is_pipe = bool(pipe_res and pipe_res.get("is_pipe"))
    deal_score = pipe_res.get("deal_score") if pipe_res else None
    pipe_toxic = (pipe_res.get("toxic_signals") or []) if pipe_res else []

    if is_pipe:
        filing_date = pipe_res.get("filing_date")
        filing_url = pipe_res.get("filing_url")
        if (deal_score is not None and deal_score <= 2) or pipe_toxic:
            severity = "HIGH"
            primary_label = "TOXIC PIPE"
            flags.append(f"Toxic PIPE 8-K (score {deal_score or '?'}/5)")
        else:
            severity = "MEDIUM"
            primary_label = "PIPE 8-K"
            flags.append(f"Recent PIPE 8-K (score {deal_score or '?'}/5)")

    matched_forms: List[str] = []
    for f in (sec_filings or []):
        form = str(f.get("form") or f.get("form_type") or "").upper()
        if any(form.startswith(prefix) for prefix in ("S-3", "424B5", "424B", "F-3", "S-1")):
            if form not in matched_forms:
                matched_forms.append(form)
            if not filing_date and f.get("filed"):
                filing_date = str(f.get("filed"))
            if not filing_url and f.get("url"):
                filing_url = str(f.get("url"))

    if any(f.startswith("424B5") for f in matched_forms):
        severity = "HIGH"
        if not primary_label:
            primary_label = "424B5 ATM"
        flags.append("Active 424B5 ATM / Offering Prospectus")
    if any(f.startswith(("S-3", "F-3")) for f in matched_forms):
        if severity != "HIGH":
            severity = "HIGH" if matched_forms else "MEDIUM"
        if not primary_label:
            primary_label = "S-3 SHELF"
        flags.append("Active S-3/F-3 Shelf Registration")
    elif any(f.startswith("S-1") for f in matched_forms):
        if severity == "NONE":
            severity = "MEDIUM"
        if not primary_label:
            primary_label = "S-1 REG"
        flags.append("Recent S-1 Registration")

    if toxic_hits:
        severity = "HIGH"
        if not primary_label:
            primary_label = "TOXIC WARRANTS"
        flags.append(f"Toxic financing/warrant language ({len(toxic_hits)} SEC hits)")

    if pipe_toxic:
        flags.append(f"Toxic terms: {', '.join(pipe_toxic[:3])}")

    return {
        "ticker": normalize_ticker(ticker),
        "has_dilution_risk": severity != "NONE",
        "severity": severity,  # "HIGH" | "MEDIUM" | "NONE"
        "label": primary_label or ("DILUTION" if severity != "NONE" else ""),
        "flags": flags,
        "forms": matched_forms[:5],
        "is_pipe": is_pipe,
        "deal_score": deal_score,
        "filing_date": filing_date,
        "filing_url": filing_url,
        "scanned_at": datetime.now(EASTERN_TZ).isoformat(),
    }


def scan_ticker_dilution(
    ticker: str,
    anchor_date: Optional[str] = None,
    *,
    force: bool = False,
) -> dict:
    """
    Scan a single ticker for PIPE 8-K + S-3/424B5/toxic warrant filings,
    persisting PIPE results into `pipe_filings` and caching the badge in Redis.
    """
    sym = normalize_ticker(ticker)
    date_str = anchor_date or datetime.now(EASTERN_TZ).strftime("%Y-%m-%d")
    cache_key = f"{DILUTION_BADGE_PREFIX}{sym}"

    if not force:
        cached = get_json(cache_key)
        if isinstance(cached, dict):
            return cached

    from services.pipe_service import detect_pipe_filing
    from services.risk_service import _get_sec_dilution_filings, _get_sec_toxic_search

    pipe_res = None
    try:
        pipe_res = detect_pipe_filing(sym, anchor_date=date_str, force=force)
    except Exception as exc:
        log.warning("[dilution_scanner] PIPE scan failed for %s: %s", sym, exc)

    sec_filings: List[dict] = []
    try:
        raw_sec = _get_sec_dilution_filings(sym)
        if isinstance(raw_sec, list):
            sec_filings = raw_sec
    except Exception as exc:
        log.warning("[dilution_scanner] SEC shelf/424B scan failed for %s: %s", sym, exc)

    toxic_hits: List[dict] = []
    try:
        raw_toxic = _get_sec_toxic_search(sym)
        if isinstance(raw_toxic, list):
            toxic_hits = raw_toxic
    except Exception as exc:
        log.warning("[dilution_scanner] SEC toxic search failed for %s: %s", sym, exc)

    badge = classify_dilution_badge(sym, pipe_res, sec_filings, toxic_hits)
    set_json(cache_key, badge, DILUTION_BADGE_TTL)
    return badge


def scan_top_gappers_dilution(
    tickers: Optional[List[str]] = None,
    *,
    limit: int = 20,
    anchor_date: Optional[str] = None,
    force: bool = False,
) -> dict:
    """
    Pre-market / on-demand scanner over the top N live gappers (default 20).
    Populates `pipe_filings` and Redis dilution badge cache.
    """
    date_str = anchor_date or datetime.now(EASTERN_TZ).strftime("%Y-%m-%d")

    if tickers is None:
        try:
            from services.live_screener import get_live_gainers
            snap = get_live_gainers(force=False)
            tickers = [
                g["ticker"] for g in (snap.get("gainers") or [])[:limit] if g.get("ticker")
            ]
        except Exception as exc:
            log.warning("[dilution_scanner] Failed to load live gappers: %s", exc)
            tickers = []

    norm_tickers = [normalize_ticker(t) for t in tickers[:limit] if t]
    results: List[dict] = []
    flagged = 0

    for sym in norm_tickers:
        badge = scan_ticker_dilution(sym, anchor_date=date_str, force=force)
        results.append(badge)
        if badge.get("has_dilution_risk"):
            flagged += 1

    return {
        "date": date_str,
        "scanned": len(results),
        "flagged": flagged,
        "badges": {b["ticker"]: b for b in results},
    }


def get_dilution_badges(tickers: List[str]) -> Dict[str, dict]:
    """
    Fast O(1) batch lookup for Live Screener rows.
    Reads Redis badge cache first, then falls back to `pipe_filings` + `daily_gainers.dilution_risk`
    in PostgreSQL (never makes SEC network calls on the request path).
    """
    if not tickers:
        return {}

    norm = [normalize_ticker(t) for t in tickers if t]
    badges: Dict[str, dict] = {}
    missing: List[str] = []

    for sym in norm:
        cached = get_json(f"{DILUTION_BADGE_PREFIX}{sym}")
        if isinstance(cached, dict):
            badges[sym] = cached
        else:
            missing.append(sym)

    if not missing:
        return badges

    try:
        import json
        from database import get_connection

        with get_connection() as conn:
            rows = conn.execute(
                """SELECT DISTINCT ON (ticker)
                          ticker, filing_date, is_pipe, toxic_signals, deal_score, filing_url
                   FROM pipe_filings
                   WHERE ticker = ANY(%s)
                   ORDER BY ticker, scanned_at DESC""",
                (missing,),
            ).fetchall()

            for r in rows:
                sym = r["ticker"]
                toxic = []
                try:
                    toxic = json.loads(r.get("toxic_signals") or "[]")
                except Exception:
                    pass
                badge = classify_dilution_badge(
                    sym,
                    {
                        "is_pipe": r.get("is_pipe"),
                        "deal_score": r.get("deal_score"),
                        "toxic_signals": toxic,
                        "filing_date": r.get("filing_date"),
                        "filing_url": r.get("filing_url"),
                    },
                    sec_filings=[],
                    toxic_hits=[],
                )
                badges[sym] = badge

            # Also pick up existing daily_gainers.dilution_risk flags if no pipe_filings row yet
            still_missing = [s for s in missing if s not in badges]
            if still_missing:
                dg_rows = conn.execute(
                    """SELECT DISTINCT ON (ticker) ticker, dilution_risk
                       FROM daily_gainers
                       WHERE ticker = ANY(%s) AND dilution_risk IS NOT NULL AND dilution_risk != ''
                       ORDER BY ticker, date DESC""",
                    (still_missing,),
                ).fetchall()
                for r in dg_rows:
                    risk_str = str(r.get("dilution_risk") or "").strip().upper()
                    if risk_str in ("HIGH", "EXTREME", "CRITICAL"):
                        badges[r["ticker"]] = {
                            "ticker": r["ticker"],
                            "has_dilution_risk": True,
                            "severity": "HIGH",
                            "label": "DILUTION RISK",
                            "flags": [f"Historical dilution_risk={risk_str}"],
                            "forms": [],
                            "is_pipe": False,
                            "deal_score": None,
                            "filing_date": None,
                            "filing_url": None,
                        }
    except Exception as exc:
        log.debug("[dilution_scanner] DB badge fallback skipped: %s", exc)

    return badges

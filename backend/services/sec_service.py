"""
sec_service.py — Shared SEC EDGAR data fetcher.

Uses the public EDGAR APIs (no key required, just a User-Agent header):
  - Submissions API: https://data.sec.gov/submissions/CIK{cik}.json
  - EFTS full-text search: https://efts.sec.gov/LATEST/search-index?q=...
  - Company facts: https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json

Rate limit: 10 requests/second per SEC policy.
"""
import time
import logging
import requests
from datetime import datetime, timedelta, timezone
from pydantic import TypeAdapter, ValidationError
from config import Config
from validation.external_schemas import SECEFTSSource, SECCompanyFactShare

log = logging.getLogger(__name__)

_HEADERS = {'User-Agent': Config.SEC_USER_AGENT, 'Accept-Encoding': 'gzip, deflate'}
_TICKER_TO_CIK_URL = 'https://www.sec.gov/files/company_tickers.json'
_SUBMISSIONS_URL   = 'https://data.sec.gov/submissions/CIK{cik}.json'
_FACTS_URL         = 'https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json'
_EFTS_URL          = 'https://efts.sec.gov/LATEST/search-index'

# Module-level CIK cache to avoid repeated lookups in a single process lifetime
_cik_cache: dict[str, str] = {}


# ---------------------------------------------------------------------------
# CIK Resolution
# ---------------------------------------------------------------------------

def get_cik_from_ticker(ticker: str) -> str | None:
    """Resolve a ticker to its zero-padded 10-digit CIK. Returns None if not found."""
    ticker = ticker.upper()
    if ticker in _cik_cache:
        return _cik_cache[ticker]

    import json
    import os
    import time

    cache_path = os.path.join(Config.STORAGE_PATH, 'sec_cik_map.json')
    cache_valid = False

    if os.path.exists(cache_path):
        mtime = os.path.getmtime(cache_path)
        if time.time() - mtime < 86400:
            try:
                with open(cache_path, 'r') as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict) and loaded:
                        _cik_cache.update(loaded)
                        cache_valid = True
            except Exception as e:
                log.warning(f'[SEC] Failed to read CIK cache file: {e}')

    if cache_valid and ticker in _cik_cache:
        return _cik_cache[ticker]

    if cache_valid:
        return None

    try:
        log.info(f'[SEC] Downloading fresh CIK mapping from SEC...')
        resp = requests.get(_TICKER_TO_CIK_URL, headers=_HEADERS, timeout=10)
        resp.raise_for_status()
        data = resp.json()

        fresh_map = {}
        for entry in data.values():
            sym = entry.get('ticker', '').upper()
            if sym:
                fresh_map[sym] = str(entry['cik_str']).zfill(10)

        if fresh_map:
            _cik_cache.update(fresh_map)
            try:
                os.makedirs(Config.STORAGE_PATH, exist_ok=True)
                with open(cache_path, 'w') as f:
                    json.dump(fresh_map, f)
            except Exception as e:
                log.warning(f'[SEC] Failed to write CIK cache file: {e}')

            return _cik_cache.get(ticker)
    except Exception as e:
        log.warning(f'[SEC] CIK lookup failed for {ticker}: {e}')
        if os.path.exists(cache_path):
            try:
                with open(cache_path, 'r') as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict) and loaded:
                        _cik_cache.update(loaded)
                        return _cik_cache.get(ticker)
            except Exception:
                pass

    return None


# ---------------------------------------------------------------------------
# Filings (Submissions API)
# ---------------------------------------------------------------------------

def get_recent_filings(ticker: str, forms: list[str] | None = None,
                       days_back: int = 180, n: int = 20) -> list[dict]:
    """
    Return recent SEC filings for a ticker, filtered by form type.

    Args:
        ticker:    Stock ticker symbol.
        forms:     List of form types to include (e.g. ['S-3', '8-K', '424B3']).
                   If None, returns all form types.
        days_back: How far back to search (default 180 days).
        n:         Max number of filings to return.

    Returns:
        List of dicts: {form, filed, description, accession_number, url}
    """
    forms = [f.upper() for f in (forms or [])]
    cik = get_cik_from_ticker(ticker)
    if not cik:
        log.warning(f'[SEC] No CIK for {ticker}')
        return []

    cutoff = datetime.now(timezone.utc) - timedelta(days=days_back)

    try:
        _sleep()
        resp = requests.get(_SUBMISSIONS_URL.format(cik=cik), headers=_HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        log.warning(f'[SEC] Submissions fetch failed for {ticker}: {e}')
        return []

    recent = data.get('filings', {}).get('recent', {})
    form_types   = recent.get('form', [])
    filed_dates  = recent.get('filingDate', [])
    descriptions = recent.get('primaryDocument', [])
    accessions   = recent.get('accessionNumber', [])

    results = []
    for form, filed, desc, acc in zip(form_types, filed_dates, descriptions, accessions):
        try:
            filed_dt = datetime.strptime(filed, '%Y-%m-%d').replace(tzinfo=timezone.utc)
        except ValueError:
            continue

        if filed_dt < cutoff:
            continue
        if forms and not any(form.upper().startswith(f) for f in forms):
            continue

        acc_clean = acc.replace('-', '')
        url = f'https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc_clean}/{desc}'
        results.append({
            'form':             form,
            'filed':            filed,
            'description':      desc,
            'accession_number': acc,
            'url':              url,
        })

        if len(results) >= n:
            break

    return results


# ---------------------------------------------------------------------------
# EFTS Full-Text Search
# ---------------------------------------------------------------------------

def search_filings_text(ticker: str, keywords: list[str],
                        days_back: int = 60, n: int = 10) -> list[dict]:
    """
    Search SEC EDGAR full-text for a ticker + keywords (e.g. toxic financing terms).

    Returns list of dicts: {entity_name, file_date, form_type, description, url}
    """
    query = f'"{ticker}" ' + ' '.join(f'"{k}"' for k in keywords)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days_back)).strftime('%Y-%m-%d')

    params = {
        'q':        query,
        'dateRange': 'custom',
        'startdt':  cutoff,
        'forms':    '8-K,S-3,424B3,S-1',
        '_source':  'file_date,entity_name,form_type,display_names,file_num',
        'hits.hits.total.value': n,
    }

    try:
        _sleep()
        resp = requests.get(_EFTS_URL, headers=_HEADERS, params=params, timeout=15)
        resp.raise_for_status()
        hits = resp.json().get('hits', {}).get('hits', [])
    except Exception as e:
        log.warning(f'[SEC EFTS] Search failed ({query[:60]}): {e}')
        return []

    results = []
    for hit in hits[:n]:
        raw_src = hit.get('_source', {})
        try:
            src = SECEFTSSource.model_validate(raw_src)
        except ValidationError:
            # Malformed hit — skip rather than crash
            continue
        results.append({
            'entity_name': src.entity_name or '',
            'file_date':   src.file_date or '',
            'form_type':   src.form_type or '',
            'description': (src.display_names[0] if src.display_names else ''),
        })
    return results


# ---------------------------------------------------------------------------
# Company Facts (XBRL — shares outstanding trend)
# ---------------------------------------------------------------------------

def get_shares_history(ticker: str, n_periods: int = 8) -> list[dict]:
    """
    Return common shares outstanding from SEC XBRL company facts.
    Useful for detecting dilution trends over recent quarters.

    Returns list of dicts: {end_date, shares, form}
    """
    cik = get_cik_from_ticker(ticker)
    if not cik:
        return []

    try:
        _sleep()
        resp = requests.get(_FACTS_URL.format(cik=cik), headers=_HEADERS, timeout=15)
        resp.raise_for_status()
        facts = resp.json()
    except Exception as e:
        log.warning(f'[SEC] Company facts fetch failed for {ticker}: {e}')
        return []

    # CommonStockSharesOutstanding is the most reliable field
    us_gaap = facts.get('facts', {}).get('us-gaap', {})
    shares_data = (
        us_gaap.get('CommonStockSharesOutstanding', {}) or
        us_gaap.get('SharesOutstanding', {})
    )
    units = shares_data.get('units', {})
    share_entries = units.get('shares', [])

    # Filter to 10-Q / 10-K filings via Pydantic; invalid entries are dropped
    _ta = TypeAdapter(list[SECCompanyFactShare])
    try:
        parsed = _ta.validate_python(share_entries)
    except ValidationError as exc:
        log.warning(f'[SEC] CompanyFacts schema mismatch for {ticker}: {exc}')
        return []

    filtered = [e for e in parsed if (e.form or '').startswith('10-')]
    filtered.sort(key=lambda x: x.end or '', reverse=True)

    return [
        {'end_date': e.end, 'shares': e.val, 'form': e.form}
        for e in filtered[:n_periods]
        if e.end and e.val is not None
    ]


def get_sec_financials(ticker: str) -> dict:
    """
    Query SEC XBRL Company Facts to retrieve cash position and operating cash flow.
    Returns dict: {'cash': float | None, 'operating_cash_flow': float | None}
    """
    cik = get_cik_from_ticker(ticker)
    if not cik:
        return {}

    try:
        _sleep()
        resp = requests.get(_FACTS_URL.format(cik=cik), headers=_HEADERS, timeout=15)
        resp.raise_for_status()
        facts = resp.json()
    except Exception as e:
        log.warning(f'[SEC] Company facts fetch failed for {ticker}: {e}')
        return {}

    us_gaap = facts.get('facts', {}).get('us-gaap', {})
    
    # 1. Parse Cash
    cash_val = None
    for k in [
        'CashAndCashEquivalentsAtCarryingValue',
        'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents',
        'Cash',
    ]:
        if k in us_gaap:
            units = us_gaap[k].get('units', {})
            for u in units.values():
                if isinstance(u, list) and u:
                    entries = [e for e in u if (e.get('form', '') or '').startswith('10-')]
                    if entries:
                        entries.sort(key=lambda x: x.get('end', ''), reverse=True)
                        cash_val = float(entries[0]['val'])
                        break
            if cash_val is not None:
                break

    # 2. Parse Operating Cash Flow (OCF)
    ocf_val = None
    for k in [
        'NetCashProvidedByUsedInOperatingActivities',
        'NetCashProvidedByUsedInOperatingActivitiesContinuingOperations',
    ]:
        if k in us_gaap:
            units = us_gaap[k].get('units', {})
            for u in units.values():
                if isinstance(u, list) and u:
                    entries = [e for e in u if (e.get('form', '') or '').startswith('10-')]
                    if entries:
                        entries.sort(key=lambda x: x.get('end', ''), reverse=True)
                        ocf_val = float(entries[0]['val'])
                        break
            if ocf_val is not None:
                break

    return {
        'cash': cash_val,
        'operating_cash_flow': ocf_val,
    }


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _sleep(s: float = 0.12):
    """Respect SEC's 10 req/s guideline."""
    time.sleep(s)

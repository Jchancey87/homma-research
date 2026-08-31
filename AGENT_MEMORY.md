# Active Agent Memory & Decisions (AGENT_MEMORY.md) 🧠

> ⚠️ STRICT CONSTRAINT: Keep under 500 tokens. Prune/delete stale info.

## 🌿 Branch: master (Persistent Core Decisions)
* **Sector Relative Strength (OneOption strategy concept):** Replaced `MarketRegimeCard` with `SectorStrengthCard` measuring 11 GICS sector SPDR ETFs vs SPY intraday. Powered by `services/sector_strength_service.py` (`build_sector_strength`) and `/api/market/sector-strength`.
* **MTF S/R Scanner Engine (ADR 0007):** Stateless S/R calculation and 100-point rebalanced confluence matrix in `backend/services/mtf_sr_service.py`. Generates Tier 1 Daily, Tier 2 5-min, and Coincident levels. Streamed via Schwab Streamer loop to Redis & `/api/market/mtf-scanner`. Rendered in `MTFScannerWidget.tsx`.
* **Alert System DISABLED (2026-08-06):** `ALERTS_DISABLED = True` in `stream_client.py` (skips Redis publish + Telegram) and `tasks/alerts.py` (no-ops both Celery tasks). DB writes still run. Flip both flags to `False` to re-enable. Migration needed before TS import: `sql/ts_alerts_source_migration.sql`.
* **TradeStation Import:** `POST /api/ts-alerts/import/csv` and `/json` in `fastapi_app/routers/ts_alerts.py`. Populates `screener_alerts` with `source='tradestation'`. Charts TBD.

## 👤 Session
* **Status:** Complete.
* **MTF S/R Level Matrix Redesign:** Redesigned `MTFScannerWidget.tsx` into a high-density Level Matrix execution table with single-row controls (presets, search, filter drawer, audio toggle), immediate support/resistance target prices, breakout/status badges, confluence score dials, and direct alert links.
* **RVOL 10-Day Volume Calculation Fix:** Corrected Schwab volume field mapping (`avg10DaysVolume` instead of missing `vol10DayAverage`), normalized time-of-day cumulative volume curve against 10-day volume baseline, and capped display RVOL at 99.9x.
* **Live Screener Quote Reconciliation:** `live_screener.py` batch-reconciles candidate quotes against Schwab `get_quotes` prior to ranking, filtering out unadjusted reverse stock split distortions.
* **Nightly Email Digest & Continuation Watchlist Charts:**
  - LLM Engine: OpenRouter `google/gemini-2.5-flash` for fast, structured multi-pass continuation & deep technical/fundamental evaluation.
  - Review Top 10 gainers of the extended hours session (ordered by extended_change_pct/gap_pct).
  - AI Continuation Analysis evaluating top 10 to select & rank Top 5 continuation candidates (saved to `continuation_picks`).
  - Calculate key technical levels for next-day level alerts (Breakout/HOD, PM High, VWAP, Support S1/S2, Resistance R1/R2, Invalidation/Stop, ATR-14).
  - Standalone and embedded Python candlestick chart generator (`services/digest_chart_service.py`) plotting OHLCV + EMA ribbon + VWAP + horizontal key level lines with price labels.
  - Enhanced Nightly Email Digest with HTML formatting, key levels alert matrix, and inline CID-embedded chart images.
  - CLI script support (`--dry-run`, `--ticker`, `--save-watchlist`, `--date`) for on-demand printing and automated watchlist population.

### 1. Codebase Architecture Refactoring (Chunks 1–5 Completed)
- **Chunk 1 (Alert Engine)**: Decoupled alert detection into pure, stateless `backend/services/alert_detection_service.py` (ADR-0001). `stream_client.py` handles downstream DB/Redis/Telegram side-effects.
- **Chunk 2 (LLM Prompt & Transport)**: Extracted `LLMTransport` (`backend/llm/transport.py`), pure prompt builders (`backend/llm/prompts.py`), and domain analyzers (`backend/llm/analyzers/`). `llm_client.py` is a thin facade maintaining 100% test compatibility (ADR-0002).
- **Chunk 3 (Screener Pipeline & Cache)**: Extracted pure math to `backend/services/screener_metrics.py`, thread-safe cache to `backend/services/screener_cache.py`, and API candidate sourcing to `backend/services/screener_source.py`. `live_screener.py` is a thin ~150-line orchestrator (ADR-0003).
- **Chunk 4 (Frontend API Client)**: Modularized `frontend/lib/api.ts` into `client.ts`, `types.ts`, `gainers.ts`, `alerts.ts`, `market.ts`, and `analysis.ts` under `frontend/lib/api/`. `api.ts` serves as a transparent barrel export facade (ADR-0004).
- **Chunk 5 (Fat Routers & RFC-001)**: Extracted `MarketService` (`market_service.py`), `GainersService` (`gainers_service.py`), and `AnalysisService` (`analysis_service.py`) out of routers to enforce RFC-001 thin router rules (ADR-0005).

### 2. Schwab API & Data
* **Thread-Safety:** `get_http_client()` uses `threading.local()`. Never share client across threads.
* **Unified Candidate Pulling:** Primary source is Schwab Movers, fallback/enrich from TV, plus watchlists. Limit to 150. TV never overwrites Schwab unless its % change is strictly higher.
* **Live Quotes (RFC-004 QW-1):** All router-side batch quote fetching goes through `services.live_quotes_service.get_live_quotes(tickers, *, polygon_api_key=None)`. Returns `dict[ticker, NormalizedQuote]`.

### 3. Alerts & Hysteresis State Machine
* **Scope:** Evaluate symbols in `self.watchlist_symbols` only.
* **Triggers:** VWAP crossover uses hysteresis state ('above'/'below') ±2.0 buffer. NEAR_HOD_RADAR breakout triggers on live price tick exceeding previous session high. Cooldowns use `alerts.should_fire_alert`.
* **Tier Naming Convention:** `priority_tier` = Alert Tier (confluence score signal strength). `catalyst_tier` = Catalyst Tier (LLM news quality rating). Never mix these concepts.

### 4. Validation Helpers (RFC-004 QW-4)
* **Ticker normalisation:** `from validation import normalize_ticker` — uppercase + strip.
* **US/Eastern tz:** `from validation import EASTERN_TZ` — `pytz.timezone("America/New_York")` singleton. Replaces raw `pytz.timezone(...)` constructors everywhere.

### 5. Testing & DevOps
* **AsyncPG Forward Returns (Alerts Analytics):** `_forward_returns_for_alerts` in `services/alerts_analytics.py` executes sequentially across the single connection to prevent asyncpg `InterfaceError` concurrent operation failures.
* **Timezone Modernization:** All legacy `datetime.utcnow()` calls replaced with `datetime.now(timezone.utc)` across routers and services.
* **Lifespan Management:** Redis WebSocket subscriber starts and stops cleanly in `main.py` lifespan; removed deprecated `@router.on_event` decorators.


# Active Agent Memory & Decisions (AGENT_MEMORY.md) 🧠

> ⚠️ STRICT CONSTRAINT: Keep under 500 tokens. Prune/delete stale info.

## 🌿 Branch: master (Persistent Core Decisions)
* **Sector Relative Strength (OneOption strategy concept):** Replaced `MarketRegimeCard` with `SectorStrengthCard` measuring 11 GICS sector SPDR ETFs vs SPY intraday. Powered by `services/sector_strength_service.py` (`build_sector_strength`) and `/api/market/sector-strength`.
* **MTF S/R Scanner Engine (ADR 0007):** Stateless S/R calculation and 100-point rebalanced confluence matrix in `backend/services/mtf_sr_service.py`. Generates Tier 1 Daily, Tier 2 5-min, and Coincident levels. Streamed via Schwab Streamer loop to Redis & `/api/market/mtf-scanner`. Rendered in `MTFScannerWidget.tsx`.
* **Alert System DISABLED (2026-08-06):** `ALERTS_DISABLED = True` in `stream_client.py` (skips Redis publish + Telegram) and `tasks/alerts.py` (no-ops both Celery tasks). DB writes still run. Flip both flags to `False` to re-enable. Migration needed before TS import: `sql/ts_alerts_source_migration.sql`.
* **TradeStation Import & Chart Playbook:** `POST /api/ts-alerts/import/csv` and `/json` in `fastapi_app/routers/ts_alerts.py` with `generate_charts` flag. Endpoints `POST /api/ts-alerts/{alert_id}/generate-chart` and `/generate-missing-charts` powered by `backend/services/alert_chart_service.py`.
* **Live AI Tape Reader & Setup Coach:** Micro-tape metrics (pullbacks, volume dryup, 9 EMA, psych walls) and real-time tactical commentary powered by `services/tape_reader_service.py` via `/api/market/tape-coach/{ticker}`. Rendered in `TapeCoachWidget.tsx` with Web Speech API voice callouts.
* **Dedicated MTF S/R Scanner Page:** Restored orphaned `MTFScannerWidget` to dedicated route `/scanner` and added desktop/mobile links to `NavBar.tsx`.
* **Tier 1 Security & Auth (`fastapi_app/security.py`, `rate_limit.py`, `llm/sanitizer.py`, `frontend/proxy.js`):** Auth middleware enforces Bearer / `X-API-Key` / `?token=` / Pangolin trusted headers on all mutating routes, `/storage/*` (allowlisted `charts/` & `screenshots/` + extensions), `/api/market/tape-coach/*`, `/api/market/debug/*`, and `/ws/alerts`. `proxy.js` strips untrusted identity/forwarded headers, sanitizes CRLF, and strictly validates WS Origin against `ALLOWED_ORIGINS`. Redis LLM rate limiter (12/min + 3 `force=true`/ticker/hr + 2M/day `LLM_DAILY_TOKEN_BUDGET`) only trusts XFF from `trusted_proxy_ips`. XML prompt sandboxing (`wrap_untrusted` + auto-guardrail in `LLMTransport.chat`), RSS SSRF URL validation, bounded uploads + PNG/JPEG/WebP magic-byte verification, configurable `asyncpg` TLS (`DB_SSL_MODE`/`sslmode`), DSN log redaction, and `127.0.0.1` uvicorn bind.
* **Alembic & Native `DATE` Schema:** Alembic baselined (`0001_baseline` → `0002_normalize_dates_indexes`). Migrated 5 `TEXT` date columns to `DATE` + added `idx_rss_feed_pool_status_published` & `idx_llm_jobs_status_updated`. Use `coerce_date()` in `asyncpg` queries. Retention pruning (30d RSS / 90d jobs) & 5m stuck-job watchdog scheduled in `scheduler.py`.
* **Integration Health Monitor:** `GET /api/health/integrations` (`services/integration_health_service.py`) reports DB, Redis, Schwab 7-day OAuth countdown, Polygon/FMP, Celery heartbeat; surfaced in `NavBar.tsx` warning banner.
* **Tier 2 AI Pipeline, Scheduler, Caching & Bundle Diet:** `LLMTransport` supports `AsyncOpenAI`, Pydantic `response_format` (`llm/schemas.py`), multimodal images, and SSE `astream_chat`. `ContinuationAnalyzer` + `get_continuation_analysis` run tickers & Bull/Bear branches in parallel (`asyncio.gather`). Unified 1-click streaming **AI Trade Plan** (`POST /api/research/trade-plan/stream`, `trade_plan_service.py`, `TradePlanView.tsx`, direct unbuffered proxy route in `proxy.js`). Single scheduler (`celery-beat` via `tasks/scheduled_tasks.py`; APScheduler removed from `main.py`). Redis TTL cache (`services/redis_cache.py`) backs breadth, calendar, sector-strength, cmd-summary, and tape-coach; `database.py` uses `ThreadedConnectionPool`. `routers/market.py` shrunk to 114 lines (RFC-001). WS Pub/Sub pushes `screener_snapshot`, `breadth_update`, `command_summary_update`, `momentum_breadth_update`, and `llm_job_update`. `HeatMap.tsx` rewritten in Tailwind Grid/SVG; `react-plotly.js` uninstalled.
* **Tier 3 Terminal UX, Edge Matrix & Pre-Market Dilution Scanner:** Consolidated `NavBar.tsx` to 5 workspaces (`Terminal`, `Scanner`, `Research`, `Journals`, `Watchlist`), enforced Dark-Only mode (`layout.tsx`), and mounted global `Cmd+K`/`/` `CommandPalette.tsx` + right-hand `TickerWorkspaceDrawer.tsx` (mini Lightweight Chart, MTF S/R, Tape Coach, cached/live Go/No-Go Trade Plan) via `TerminalWorkspaceProvider.tsx`. `edge_analytics_service.py` (`GET /api/gainers/edge-matrix`, `SetupEdgeMatrix.tsx`) joins `daily_gainers`, `pump_classifications`, `continuation_picks`, and `screener_alerts` (15m MFE/MAE) and injects grounded edge + `continuation_reflections` lessons into Trade Plan & Tape Coach prompts. `dilution_scanner_service.py` (scheduled pre-market in `celery-beat` + `POST /api/gainers/dilution-scan`) populates `pipe_filings` & Redis dilution badges surfaced in `LiveGainers` / `GainerTable.tsx`.

## 👤 Session
* **Status:** Complete (All Quick Wins + Tiers 1–3 of `docs/UPGRADE_SPEC_2026.md`).
* **Goal:** Completed Tier 3 Terminal UX, Setup Edge Matrix + grounded AI memory, and automated pre-market PIPE/SEC dilution scanner. Ready to commit & deploy.
* **Assumptions:** Single user workstation; live DB at `192.168.0.201:5432` migrated to `0002_normalize_dates_indexes (head)`; Pangolin fronts `proxy.js:3000`.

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


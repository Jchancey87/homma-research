# Homma Research — Codebase Review & Upgrade Spec Sheet (Nov 2026)

> **Audit Date:** 2026-11-26  
> **Scope:** Security, Database Integrity, Performance & Modern AI/LLM Upgrades, and UI/UX  
> **Horizon:** Quick Wins (Half-Day) + 3 Achievable Project Tiers (1–2 Weeks)

---

## 1. Product Diagnosis & Live Telemetry

### Core Idea
Per [PRODUCT.md](../PRODUCT.md), [DESIGN.md](../DESIGN.md), and [ARCHITECTURE.md](./ARCHITECTURE.md), **Homma Research** is a solo small-cap momentum trader's command terminal built around the 4:00–9:30 AM pre-market briefing and live intraday execution loop:

1. **Pre-market triage:** Filter 500+ gappers into a "Watchlist of 3" in <30 seconds using Gap %, RVOL, Float, Catalyst Tier, and Repeat Runner history.
2. **Intraday execution:** Track live Level 1 ticks, Multi-Timeframe S/R levels, Warrior patterns, and the AI Tape Coach.
3. **Deep forensic research:** Parallel on-demand AI modules (Deep Research + Chart Vision, Risk/Dilution/SEC, Catalyst Quality, Deep Context Playbook).
4. **Post-market feedback loop:** Nightly Continuation Picks, Reflections (`lessons_json`), and Alert Review (MFE/MAE scorecards).

### Live Database Usage Snapshot (`2026-11-26`)
- **Active core:**
  - `daily_gainers`: ~8,395 rows (plus Nov 2026 backfill → 8,645+)
  - `screener_alerts`: 22,300 rows
  - `rss_feed_pool`: 42,013 rows (26 MB)
  - `curated_rss_items`: 22,874 rows (15 MB)
  - `pump_classifications`: 2,316+ rows
  - `stock_fundamentals`: 2,064 rows
  - `llm_jobs`: 1,448 rows
  - `research_cache`: 565 rows
  - `watchlist`: 244 rows
  - `continuation_picks`: 136 rows
- **Underused / stalled:** `pipe_filings` (**0 rows**), `observations` (**1 row**), `chart_captures` (**3 rows**).
- **Operational health red flags:**
  - `llm_jobs` status distribution: `759 done`, `538 error`, `143 pending`, `8 running` (**47.6% non-completed rate**).
  - Real-time alert publishing is hard-disabled in source constants (`ALERTS_DISABLED = True`).

---

## 2. Codebase Audit Findings

### A. Security
| Severity | Finding | Evidence |
|---|---|---|
| **High** | **Zero auth on all 15 API routers & WebSockets.** Every mutation (`POST`/`PUT`/`DELETE` on watchlist, charts, RSS, alert config, TS import, paid LLM jobs) and `/ws/*` only uses `Depends(get_db)` while `uvicorn` binds `0.0.0.0:5000` and `NEXT_PUBLIC_API_URL` targets `https://homma-research.homma.casa`. | [main.py](../backend/fastapi_app/main.py#L143-L172), [ecosystem.config.js](../ecosystem.config.js#L6-L7) |
| **High** | **Hardcoded DB credentials & plaintext LAN transport.** `journal:journal1@192.168.0.201:5432` with `sslmode=disable` is hardcoded as fallbacks in source files; `docker-compose.yml` uses `journal:journal`. | [config.py](../backend/config.py#L37-L40), [stream_client.py](../momentum_screener/schwab/stream_client.py#L48), [docker-compose.yml](../docker-compose.yml#L9-L10) |
| **High** | **Unbounded LLM cost amplification.** `/api/research*`, `/api/continuation`, `/api/sentiment`, and `/api/market/tape-coach/{ticker}` accept `force: true` with no rate limiting or daily token budget. | [analysis.py](../backend/fastapi_app/routers/analysis.py#L71-L120) |
| **Med** | **Broad static storage exposure & unguarded upload reads.** `/storage` mounts the parent of `storage/charts` publicly without auth; `upload_chart` reads the full upload into RAM (`await image.read()`) before enforcing `max_upload_bytes`. | [main.py](../backend/fastapi_app/main.py#L175-L178), [charts.py](../backend/fastapi_app/routers/charts.py#L86-L91) |
| **Med** | **Prompt injection surface.** Untrusted StockTwits/news/SEC text and `/api/sentiment` `query` are interpolated raw into LLM prompts with no delimiter sandboxing or structured schema enforcement. | [continuation_analyzer.py](../backend/llm/analyzers/continuation_analyzer.py#L43-L60), [tape_reader_service.py](../backend/services/tape_reader_service.py) |
| **Med** | **Proxy & header hygiene.** `frontend/proxy.js` forwards raw WS upgrade headers without Origin validation or socket timeouts; `main.py` sets `Strict-Transport-Security` even on plain HTTP, omits `Content-Security-Policy`, and sets `allow_methods=["*"]` + `allow_headers=["*"]` with `allow_credentials=True`. | [proxy.js](../frontend/proxy.js#L53-L81), [main.py](../backend/fastapi_app/main.py#L101-L117) |

### B. Database Integrity
| Severity | Finding | Evidence |
|---|---|---|
| **High** | **Split `TEXT` vs `DATE` schema.** `daily_gainers.date`, `continuation_picks.date`, `chart_captures.capture_date`, `observations.date`, `pipe_filings.anchor_date`, and `research_cache.date` are `TEXT`, while `pump_classifications.date`, `price_history_daily.date`, `daily_rundowns.date`, and `continuation_reflections.date` are `DATE`. Cross-table joins require casts that disable B-tree indexes. | [schema.sql](../backend/models/schema.sql#L4-L260) |
| **High** | **No migration versioning + dual DB driver architecture.** Schema changes are scattered across `schema.sql`, `models/migrations/V012–V013`, 9 files in `backend/sql/`, `scripts/migrate_add_catalyst.sql`, and runtime DDL in `main.py` lifespan. Sync services open an unpooled `psycopg2` TCP connection per call while FastAPI uses `asyncpg`. | [database.py](../backend/database.py#L22-L27), [main.py](../backend/fastapi_app/main.py#L42-L49) |
| **Med** | **Table bloat & stale planner stats.** `rss_feed_pool` (42k rows, 26 MB) and `curated_rss_items` (23k rows, 15 MB) have no retention pruning or `(status, published_at DESC)` index; `pg_stat_user_tables` showed `n_live_tup = 0` on both (needs `VACUUM ANALYZE`). `llm_jobs` has 151 stuck `pending`/`running` rows with no timeout reaper. | Live `pg_stat_user_tables` & `pg_indexes` |
| **Med** | **Dirty `daily_gainers` rows & missing `CHECK` constraints.** 6 extreme-gap reverse-split outliers (`LGSXD` +5369%, `CCTG` +885%, `CECAF` +810% at $0.19, `SCKT` +576%, `XHG` +534%, `TGHL` +510%), 4 unnormalized mixed-case preferred tickers (`AHTpG`, `AHTpH`, `AHTpF`, `GFRr`), 320 null `float_shares`, and 48 null `rvol_15m`. | Live `daily_gainers` audit |

### C. Optimizations & Modern AI/LLM Upgrades
| Impact | Finding | Evidence |
|---|---|---|
| **Very High** | **Outdated LLM & Vision stack.** `.env` pins both `LLM_MODEL` and `DEEP_LLM_MODEL` to `google/gemini-2.5-flash`; `VISION_MODEL` is unset (defaults to retired `gemini-1.5-pro`). `LLMTransport` has no timeouts, retries, fallback models, streaming (SSE), structured JSON outputs (`response_format`), or token/cost logging, and runs blocking sync calls. | [transport.py](../backend/llm/transport.py#L53-L86), [vision_client.py](../backend/llm/vision_client.py#L33-L76), [config.py](../backend/config.py#L87-L100) |
| **High** | **Serial LLM loops & fragmented research calls.** `ContinuationAnalyzer` runs 3–4 serial calls per ticker (~31 sequential calls for 10 tickers) with zero parallelism; deep research fires 4 separate uncoordinated Celery jobs polled every 2.5s instead of streaming SSE or producing one structured, grounded trade plan. | [continuation_analyzer.py](../backend/llm/analyzers/continuation_analyzer.py#L42-L67), [FeaturePanel.tsx](../frontend/components/research/FeaturePanel.tsx#L111) |
| **High** | **Frontend polling storm + fake tick simulator.** 17+ independent `setInterval` timers hit REST endpoints despite an existing shared WebSocket (`useSharedWebSocket`). `BloombergScreenerTable.tsx` still runs a fake random tick simulator (`setInterval`). | [BloombergScreenerTable.tsx](../frontend/components/live-gainers/BloombergScreenerTable.tsx#L47-L51), [useAlertStream.ts](../frontend/components/live-gainers/useAlertStream.ts#L39-L98) |
| **Med** | **Dual schedulers + in-process caches.** Both `APScheduler` (inside FastAPI) and `celery-beat` (PM2) run simultaneously; `routers/market.py` (715 lines, violating RFC-001) caches breadth/calendar/sector-strength in process dicts instead of Redis; `_TAPE_CACHE` never evicts expired entries. | [scheduler.py](../backend/fastapi_app/scheduler.py#L40-L136), [market.py](../backend/fastapi_app/routers/market.py#L34-L106), [tape_reader_service.py](../backend/services/tape_reader_service.py#L39-L40) |
| **Med** | **Ingest & bundle debt.** `ingest_gainers.py` lacks Polygon 429 pacing, hardcodes UTC-4 (breaks after DST ended Nov 1), and uses `iloc[-1]` instead of `<= target_date`. Frontend ships `react-plotly.js` (~3.5 MB) solely for `HeatMap.tsx` and commits both `pnpm-lock.yaml` & `package-lock.json` (`NEXT_IGNORE_INCORRECT_LOCKFILE=1`). | [ingest_gainers.py](../backend/jobs/ingest_gainers.py#L481-L521), [package.json](../frontend/package.json#L8-L21) |

### D. UI/UX
| Impact | Finding | Evidence |
|---|---|---|
| **High** | **Navigation sprawl (13 routes) & orphaned page.** `/gainers` exists in `frontend/app/gainers/` but isn't in `NavBar.tsx`. Researching one ticker requires jumping across 4+ pages (`/`, `/scanner`, `/research`, `/watchlist`, `/daily-charts`). | [NavBar.tsx](../frontend/components/NavBar.tsx#L11-L240) |
| **High** | **Broken Light Mode & vertical bloat.** `NavBar` exposes a light/dark toggle, but `app/page.tsx` hardcodes `#050505`/`#1a1a1a`/`text-white` (unreadable in light mode) and stacks 7 vertical bands, burying actionable setups below the fold. | [page.tsx](../frontend/app/page.tsx#L35-L157) |
| **Med** | **Missing terminal ergonomics & silent outages.** No `Cmd+K` ticker command palette, no slide-over ticker workspace drawer, silent `catch {}` swallowing API failures as empty states (`page.tsx#L27`), and no **Schwab 7-day OAuth token expiry banner**. | [page.tsx](../frontend/app/page.tsx#L26-L44) |

---

## 3. Project Scope & 2-Week Upgrade Roadmap

### Quick Wins (Half-Day — High Leverage, Low Risk)
- [x] **Clean dirty DB rows & stale planner stats:**
  - Archive/delete the 6 reverse-split extreme-gap rows (`gap_pct > 500`) and normalize/remove the 4 mixed-case preferred tickers (`AHTpG/H/F`, `GFRr`) in `daily_gainers`.
  - Add `CHECK (ticker = UPPER(TRIM(ticker)))` constraint on `daily_gainers`.
  - Reap the 151 stuck `pending`/`running` rows in `llm_jobs` older than 1 hour to `error`.
  - Run `VACUUM ANALYZE` on `rss_feed_pool`, `curated_rss_items`, and `daily_gainers`.
- [x] **Fix `ingest_gainers.py` timezone & historical bugs:**
  - Replace hardcoded `timedelta(hours=-4)` with `EASTERN_TZ`, filter 1-min candles strictly to `target_date`, filter daily candles to `<= target_date`, and share Polygon 429 retry/pacing with [backfill_gainers.py](../backend/jobs/backfill_gainers.py).
- [x] **Remove hardcoded DB passwords & make `ALERTS_DISABLED` configurable:**
  - Strip default `journal1` credential fallbacks from [config.py](../backend/config.py) and [stream_client.py](../momentum_screener/schwab/stream_client.py) (fail fast if `DATABASE_URL` is unset).
  - Move `ALERTS_DISABLED` from code constants into `alert_configs` / `.env` with a toggle on `/alert-config` *(env-driven in `config.py`, `tasks/alerts.py`, `stream_client.py` with a persisted DB/Redis runtime toggle on `/alert-config`)*.
- [x] **Modernize LLM/Vision config & add `LLMTransport` guardrails:**
  - Configure distinct fast vs. deep reasoning models in `.env` (e.g., fast tier for tagging/Tape Coach, frontier reasoning model for Deep Research/Continuation) and configure an active multimodal vision model via OpenRouter (retiring `gemini-1.5-pro`).
  - Add `timeout=45.0`, retries with exponential backoff, fallback model support, and token/cost logging in [transport.py](../backend/llm/transport.py).
- [x] **Remove dead frontend weight & fake tick simulator:**
  - Remove the fake random `setInterval` simulator from [BloombergScreenerTable.tsx](../frontend/components/live-gainers/BloombergScreenerTable.tsx).
  - Delete `frontend/package-lock.json`, standardize on `pnpm-lock.yaml`, and remove `NEXT_IGNORE_INCORRECT_LOCKFILE=1` from [package.json](../frontend/package.json).
  - Either link `/gainers` cleanly or remove the redundant route *(linked in `NavBar.tsx` under Journals)*.

**Quick Wins Acceptance Criteria:** Zero extreme-gap/unnormalized `daily_gainers` rows, zero stuck `llm_jobs`, `ingest_gainers.py` passes DST/date-boundary tests, `LLMTransport` retries/logs cleanly, and `pnpm run build` passes without lockfile workarounds.

---

### Tier 1 — Security, Reliability & DB Foundation (Days 1–3)
1. **Defense-in-Depth Auth & Rate Limiting (`backend/fastapi_app/`)**
   - [x] Enforce bearer/API-key or Pangolin trusted-header authentication across all mutating endpoints, `/ws/*`, and `/storage/*`.
   - [x] Add Redis-backed rate limiting on all LLM endpoints and cap `force=true` refreshes per ticker/hour.
   - [x] Stream-check upload size before reading full bytes into RAM in [charts.py](../backend/fastapi_app/routers/charts.py).
   - [x] Lock down `CORS_ORIGINS` explicitly in `.env`; add Origin validation and idle timeouts to [proxy.js](../frontend/proxy.js).
2. **Alembic Migrations & Schema Normalization**
   - [x] Initialize Alembic baselined to current production schema; consolidate `backend/models/migrations/`, `backend/sql/`, and runtime DDL in `main.py`.
   - [x] Migrate `TEXT` date columns (`daily_gainers.date`, `continuation_picks.date`, `observations.date`, `research_cache.date`, `chart_captures.capture_date`) to native `DATE` and add `(status, published_at DESC)` index on `rss_feed_pool`.
   - [x] Add scheduled retention pruning (30d on `rss_feed_pool`, 90d on `llm_jobs`) and an automated watchdog marking `llm_jobs` stuck >5 min as `error`.
3. **Integration Health & Schwab OAuth Token Monitor**
   - [x] Build `GET /api/health/integrations` reporting DB, Redis, Schwab token mtime/7-day expiry countdown, Polygon/FMP quota health, and Celery worker heartbeat.
   - [x] Display a persistent warning banner in [NavBar.tsx](../frontend/components/NavBar.tsx) when the Schwab token has <24h remaining or any service is degraded; replace silent `catch {}` blocks in `app/page.tsx` with explicit error indicators.

**Tier 1 Acceptance Criteria:** Unauthenticated writes/WS connections return `401/403`, Alembic `upgrade head` is clean on staging/prod, date queries use index scans on `DATE` columns, and Schwab token expiry is visible in the UI.

---

### Tier 2 — Next-Gen AI Pipeline & Backend Performance (Days 4–7)
1. **Structured-Output, Parallel & Streaming AI Engine (`backend/llm/`)**
   - [x] Upgrade [transport.py](../backend/llm/transport.py) to support `AsyncOpenAI`, Pydantic structured outputs (`response_format`), XML sandboxing for untrusted external text (`<untrusted_news>...</untrusted_news>`), and **SSE token streaming** (`StreamingResponse`).
   - [x] Parallelize [continuation_analyzer.py](../backend/llm/analyzers/continuation_analyzer.py) using `asyncio.gather` across tickers and Bull/Bear branches (cutting nightly runtime ~4–5x).
   - [x] **Unified 1-Click AI Trade Plan:** Consolidate the 4 separate polling panels (`/research`, `/risk`, `/catalyst`, `/context`) into a single structured **Go/No-Go Trade Plan** (Setup Grade A–F, key S/R & stop/target levels, dilution/PIPE risk score, Catalyst Tier, bull/bear invalidation) synthesized with multimodal chart vision in one coherent reasoning pass, streamed live to the UI.
2. **Scheduler Consolidation & Redis Caching**
   - [x] Unify on **one** scheduler (migrate the 9 `APScheduler` jobs in [scheduler.py](../backend/fastapi_app/scheduler.py) to `celery-beat`, or have APScheduler dispatch Celery tasks exclusively without `celery-beat`).
   - [x] Move `_breadth_cache`, `_calendar_cache`, `_sector_strength_cache`, and `_TAPE_CACHE` (with TTL) into Redis; add `psycopg2.pool.ThreadedConnectionPool` for remaining sync paths.
   - [x] Extract remaining inline business logic out of 715-line [market.py](../backend/fastapi_app/routers/market.py) into `services/market_service.py` per RFC-001.
3. **WebSocket Push Migration & Bundle Diet**
   - [x] Push screener snapshots, breadth, and LLM job status updates over `useSharedWebSocket`, eliminating redundant `setInterval` polling loops across 17+ components.
   - [x] Rewrite [HeatMap.tsx](../frontend/components/HeatMap.tsx) using Tailwind CSS Grid / SVG and uninstall `react-plotly.js` (~3.5 MB bundle reduction).

**Tier 2 Acceptance Criteria:** Research UI streams live without 2.5s DB polling, nightly continuation report completes in <25% of current wall time, only one scheduler runs in PM2, and `react-plotly.js` is absent from bundle output.

---

### Tier 3 — Terminal UX & High-Alpha Trading Workflows (Week 2)
1. **Single-Screen Morning Briefing & Ticker Workspace Drawer**
   - [x] Consolidate the 13 routes into 5 focused top-level workspaces: **Terminal (`/`)**, **Scanner (`/scanner`)**, **Research (`/research`)**, **Journals (`/alerts`, `/alert-review`, `/continuation`)**, **Watchlist (`/watchlist`)**.
   - [x] Add a global **`Cmd+K` / `/` Command Palette** (jump to ticker, launch AI Trade Plan, add to watchlist, toggle alert mute) and a **Right-Hand Slide-Over Ticker Drawer** (mini Lightweight Chart + MTF S/R levels + Tape Coach + cached Go/No-Go card) so clicking any gainer never interrupts scanning.
   - [x] Enforce Dark-Only mode per [DESIGN.md](../DESIGN.md) (remove half-broken light toggle) or refactor hardcoded `#050505`/`#1a1a1a`/`text-white` classes to semantic CSS variables.
2. **Closed-Loop Edge Analytics & Grounded Journal Memory**
   - [x] Join `pump_classifications`, `daily_gainers`, `continuation_picks`, and `screener_alerts` into a **Setup Edge Matrix** (win rate, avg 15m MFE/MAE, D+1 continuation rate sliced by Float Category × Catalyst Tier × RVOL × Time-of-Day).
   - [x] Inject matching historical edge stats + `continuation_reflections` lessons directly into Research & Tape Coach prompts so AI verdicts are calibrated against *your* historical outcomes.
3. **Automated Pre-Market PIPE & SEC Dilution Scanner**
   - [x] Populate `pipe_filings` automatically during pre-market screening for the top 20 gappers (detecting active S-3 shelves, 424B5 ATMs, and toxic warrants) and surface a prominent red dilution badge directly inside Live Screener rows.

**Tier 3 Acceptance Criteria:** Trader can triage top gappers, inspect chart + MTF S/R + SEC dilution risk + AI Trade Plan from a single screen via keyboard/drawer, and AI prompts cite historical journal edge metrics.

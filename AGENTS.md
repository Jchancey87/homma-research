# Agent Guidelines (AGENTS.md)

> FastAPI + Next.js momentum trading-research platform (Schwab API, Postgres/TimescaleDB, Redis, Celery).

## Environment & Workflow
- **Dev vs. Prod:** This repo is the dev workspace; production runs from `/opt/trading-journal` (PM2, fronted by Pangolin → `proxy.js:3000`). Push changes and run `./deploy.sh` as a regular user (never `sudo`/root) to deploy.
- **Tests:** Run backend pytest with `-p no:anyio` to avoid `anyio`/`pytest-asyncio` event-loop hangs. Run targeted tests/lints after edits; full suite before commit/push/deploy.
- **Scratchpads:** Put throwaway scripts only in `scratch/` or `backend/scratch/`.

## Non-Obvious Invariants & Gotchas
- **Alerts intentionally disabled:** `ALERTS_DISABLED=true` is the `.env` default (`backend/config.py`, `momentum_screener/schwab/stream_client.py`) and can be toggled live on `/alert-config` (persisted in `alert_configs` + mirrored to Redis `alerts:disabled`); skips Redis publish + Telegram dispatch while DB writes still run. Do not re-enable unless asked.
- **`asyncpg` strictness:** Pass `coerce_date()` / Python `date`/`datetime` objects (never ISO strings) for `DATE`/`TIMESTAMPTZ` params, and execute queries sequentially on a single `asyncpg` connection (no `asyncio.gather` sharing one connection).
- **Schwab HTTP client:** `get_http_client()` uses `threading.local()` — never share a client instance across threads.
- **Shared helpers:** Use `from validation import normalize_ticker, EASTERN_TZ` and `services.live_quotes_service.get_live_quotes(...)` for batch quote fetches.
- **Schema changes:** Use Alembic (`backend/alembic/`). TimescaleDB hypertable primary keys / unique constraints must include the time partitioning column.
- **Naming:** `priority_tier` = Alert Tier (confluence score); `catalyst_tier` = Catalyst Tier (LLM news quality). Never mix them.

## Rules
- Keep responses brief, direct, and actionable, with clickable `file://` Markdown links.
- Never modify or delete existing comments, docstrings, or documentation unless explicitly asked.
- Backend routers must stay thin — see [docs/agents/backend-conventions.md](file:///home/jackc/projects/homma-research/docs/agents/backend-conventions.md).
- Keep this file minimal: only add durable gotchas or non-obvious conventions. Do not maintain session logs, changelogs, or separate memory files (`git log` and the codebase are the source of truth).

## Key Docs
| Path | Purpose |
|---|---|
| `CONTEXT.md` | Domain glossary & ubiquitous language |
| `docs/ARCHITECTURE.md` | System architecture |
| `docs/DEVOPS_GUIDE.md` | Deployment & ops |
| `docs/adr/` | Architectural Decision Records |
| `docs/agents/backend-conventions.md` | Thin router / service & testing rules (RFC-001) |
| `docs/agents/domain.md` | Domain docs & ADR reading protocol |
| `docs/agents/issue-tracker.md` | GitHub issue & wayfinder conventions |
| `docs/agents/triage-labels.md` | Triage label vocabulary |

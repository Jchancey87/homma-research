'use client'

import React, { useCallback, useEffect, useState } from 'react'
import { useRouter } from 'next/navigation'
import {
  AlertTriangle,
  Bookmark,
  Check,
  ExternalLink,
  Flame,
  Loader2,
  Mic,
  RefreshCw,
  ShieldAlert,
  X,
  Zap,
} from 'lucide-react'
import {
  addToWatchlist,
  getCachedReport,
  getMTFScanner,
  getResearchHistory,
  getTapeCoach,
  streamTradePlan,
  type MTFInPlayItem,
  type TapeCoachData,
  type TradePlanData,
} from '@/lib/api'
import MiniSessionChart from './MiniSessionChart'
import { useTerminalWorkspace } from './TerminalWorkspaceProvider'

function todayET(): string {
  try {
    return new Date().toLocaleDateString('en-CA', { timeZone: 'America/New_York' })
  } catch {
    return new Date().toISOString().slice(0, 10)
  }
}

export default function TickerWorkspaceDrawer() {
  const router = useRouter()
  const { drawerContext, closeTickerDrawer } = useTerminalWorkspace()

  const ticker = drawerContext?.ticker ?? null
  const row = drawerContext?.row

  const [mtfItem, setMtfItem] = useState<MTFInPlayItem | null>(null)
  const [mtfLoading, setMtfLoading] = useState(false)

  const [tape, setTape] = useState<TapeCoachData | null>(null)
  const [tapeLoading, setTapeLoading] = useState(false)

  const [plan, setPlan] = useState<TradePlanData | null>(null)
  const [planMeta, setPlanMeta] = useState<{ version?: number; createdAt?: string } | null>(null)
  const [planStreaming, setPlanStreaming] = useState(false)
  const [planStatus, setPlanStatus] = useState<string | null>(null)
  const [planError, setPlanError] = useState<string | null>(null)

  const [watchAdded, setWatchAdded] = useState(false)

  const loadDrawerData = useCallback(async (sym: string) => {
    setMtfItem(null)
    setTape(null)
    setPlan(null)
    setPlanMeta(null)
    setPlanError(null)
    setPlanStatus(null)
    setWatchAdded(false)

    // 1. MTF S/R lookup
    setMtfLoading(true)
    getMTFScanner({ min_price: 0.5, max_price: 500, min_rvol: 0, max_float: null, min_score: 0 })
      .then((res) => {
        const hit = (res.in_play ?? []).find((i) => i.ticker.toUpperCase() === sym)
        setMtfItem(hit ?? null)
      })
      .catch(() => {})
      .finally(() => setMtfLoading(false))

    // 2. Live AI Tape Coach
    setTapeLoading(true)
    getTapeCoach(sym, false)
      .then((t) => setTape(t))
      .catch(() => {})
      .finally(() => setTapeLoading(false))

    // 3. Cached Go/No-Go Trade Plan card
    getResearchHistory(sym, 'trade_plan', 1)
      .then(async (items) => {
        if (items.length > 0) {
          const latest = await getCachedReport(items[0].id)
          if (latest?.output) {
            const parsed = JSON.parse(latest.output)
            if (parsed?.plan) {
              setPlan(parsed.plan as TradePlanData)
              setPlanMeta({ version: latest.version, createdAt: latest.created_at })
            }
          }
        }
      })
      .catch(() => {})
  }, [])

  useEffect(() => {
    if (ticker) {
      loadDrawerData(ticker)
    }
  }, [ticker, loadDrawerData])

  const handleStreamPlanInDrawer = async (force = false) => {
    if (!ticker) return
    setPlanStreaming(true)
    setPlanError(null)
    setPlanStatus(`Streaming AI Trade Plan for ${ticker}…`)
    try {
      await streamTradePlan(
        ticker,
        { force },
        {
          onStatus: (_s, msg) => setPlanStatus(msg),
          onPlan: (ev) => {
            setPlan(ev.plan)
            setPlanMeta({ version: ev.version ?? undefined, createdAt: ev.created_at ?? undefined })
            setPlanStreaming(false)
          },
          onError: (msg) => {
            setPlanError(msg)
            setPlanStreaming(false)
          },
          onDone: () => setPlanStreaming(false),
        },
      )
    } catch (e) {
      setPlanError((e as Error)?.message ?? 'Trade Plan stream failed')
      setPlanStreaming(false)
    }
  }

  const handleAddWatchlist = async () => {
    if (!ticker) return
    try {
      await addToWatchlist({ ticker, sector: row?.sector || undefined })
      setWatchAdded(true)
    } catch { /* ignore */ }
  }

  if (!ticker) return null

  const hasDilution = row?.dilution_risk_level === 'HIGH' || row?.dilution_risk_level === 'MEDIUM' || row?.is_pipe
  const dateStr = todayET()

  return (
    <aside
      className="fixed inset-y-0 right-0 z-[80] w-full max-w-[540px] bg-[#070a0f] border-l border-[#262d38] shadow-2xl flex flex-col font-mono"
      role="dialog"
      aria-label={`${ticker} Workspace Drawer`}
    >
      {/* Top Bar */}
      <div className="flex items-center justify-between gap-2 px-4 py-3 bg-[#0c1017] border-b border-[#222933] shrink-0">
        <div className="flex items-center gap-2.5 min-w-0">
          <span className="text-lg font-black text-white tracking-wider">{ticker}</span>
          {row?.last_price != null && (
            <span className="text-sm font-bold text-gray-200">${row.last_price.toFixed(2)}</span>
          )}
          {row?.gap_pct != null && (
            <span className={`text-xs font-bold px-1.5 py-0.5 ${row.gap_pct >= 0 ? 'bg-emerald-500/15 text-[#00ff00]' : 'bg-rose-500/15 text-[#ff003c]'}`}>
              {row.gap_pct >= 0 ? '+' : ''}{row.gap_pct.toFixed(1)}%
            </span>
          )}
          {row?.rvol_15m != null && (
            <span className="text-[11px] text-amber-300">{row.rvol_15m.toFixed(1)}x RV</span>
          )}
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <button
            onClick={handleAddWatchlist}
            disabled={watchAdded}
            className="flex items-center gap-1 px-2 py-1 text-[10px] font-bold border border-[#2b323e] bg-[#12161c] text-gray-300 hover:text-amber-300 hover:border-amber-500/40 disabled:text-[#00ff00]"
            title="Add to Watchlist"
          >
            {watchAdded ? <Check size={11} /> : <Bookmark size={11} />}
            {watchAdded ? 'WATCHED' : 'WATCH'}
          </button>
          <button
            onClick={() => {
              closeTickerDrawer()
              router.push(`/research?ticker=${ticker}&date=${dateStr}&autorun=1`)
            }}
            className="flex items-center gap-1 px-2 py-1 text-[10px] font-bold border border-[#00ff00]/40 bg-emerald-950/30 text-[#00ff00] hover:bg-emerald-950/60"
            title="Open full AI Trade Plan page"
          >
            <ExternalLink size={11} />
            FULL PLAN
          </button>
          <button
            onClick={closeTickerDrawer}
            className="p-1 border border-[#2b323e] text-gray-400 hover:text-white"
            aria-label="Close ticker drawer"
          >
            <X size={14} />
          </button>
        </div>
      </div>

      {/* Prominent Red SEC/PIPE Dilution Warning Banner */}
      {hasDilution && (
        <div className="px-4 py-2 bg-rose-950/60 border-b border-rose-500/50 flex items-start gap-2 text-[11px] text-rose-200 shrink-0">
          <ShieldAlert size={14} className="text-[#ff003c] shrink-0 mt-0.5" />
          <div className="min-w-0">
            <span className="font-bold text-[#ff003c] uppercase mr-1.5">
              {row?.dilution_label || (row?.is_pipe ? 'PIPE FILINGS' : 'SEC DILUTION RISK')}
            </span>
            <span>{(row?.dilution_flags && row.dilution_flags.length > 0) ? row.dilution_flags.join(' · ') : 'Active S-3 / 424B5 / PIPE risk detected.'}</span>
          </div>
        </div>
      )}

      {/* Scrollable Workspace Body */}
      <div className="flex-1 overflow-y-auto p-3.5 space-y-3">
        {/* 1. Mini Lightweight Chart */}
        <section className="border border-[#222933] bg-black">
          <MiniSessionChart
            ticker={ticker}
            date={dateStr}
            gapPct={row?.gap_pct ?? null}
            float={row?.float_shares ?? null}
            rvol={row?.rvol_15m ?? null}
            rank={1}
            height={215}
            onExpand={() => {
              closeTickerDrawer()
              router.push(`/daily-charts?ticker=${ticker}`)
            }}
          />
        </section>

        {/* 2. MTF S/R Confluence Levels */}
        <section className="border border-[#222933] bg-[#0b0f16] p-3 space-y-2">
          <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-gray-400">
            <span className="flex items-center gap-1.5 font-bold text-amber-300">
              <Flame size={12} /> MTF S/R Levels &amp; Confluence
            </span>
            {mtfLoading && <Loader2 size={11} className="animate-spin text-gray-500" />}
          </div>

          {mtfItem ? (
            <div className="space-y-1.5 text-xs">
              <div className="grid grid-cols-3 gap-2">
                <div className="bg-[#070a0f] border border-[#1e2430] p-2">
                  <div className="text-[9px] text-gray-500">CONFLUENCE</div>
                  <div className="font-bold text-[#00ff00]">{mtfItem.score}/100</div>
                </div>
                <div className="bg-[#070a0f] border border-[#1e2430] p-2">
                  <div className="text-[9px] text-gray-500">KEY S/R ({mtfItem.sr_type})</div>
                  <div className="font-bold text-[#00f0ff]">
                    {mtfItem.sr_price != null ? `$${mtfItem.sr_price.toFixed(2)}` : '—'}
                  </div>
                </div>
                <div className="bg-[#070a0f] border border-[#1e2430] p-2">
                  <div className="text-[9px] text-gray-500">VWAP DIST</div>
                  <div className="font-bold text-gray-200">
                    {mtfItem.vwap_dist_pct != null ? `${mtfItem.vwap_dist_pct >= 0 ? '+' : ''}${mtfItem.vwap_dist_pct.toFixed(1)}%` : '—'}
                  </div>
                </div>
              </div>
              {mtfItem.signals?.length > 0 && (
                <div className="flex flex-wrap gap-1 pt-0.5">
                  {mtfItem.signals.slice(0, 4).map((sig, i) => (
                    <span key={i} className="px-1.5 py-0.5 text-[10px] bg-amber-500/10 border border-amber-500/30 text-amber-300">
                      {sig}
                    </span>
                  ))}
                </div>
              )}
            </div>
          ) : !mtfLoading ? (
            <p className="text-[11px] text-gray-500">
              No active MTF S/R confluence signal in scanner snapshot yet.
            </p>
          ) : null}
        </section>

        {/* 3. Live AI Tape Coach */}
        <section className="border border-[#222933] bg-[#0b0f16] p-3 space-y-2">
          <div className="flex items-center justify-between text-[10px] uppercase tracking-wider">
            <span className="flex items-center gap-1.5 font-bold text-[#00f0ff]">
              <Mic size={12} /> AI Tape Coach
            </span>
            <button
              onClick={() => {
                setTapeLoading(true)
                getTapeCoach(ticker, true).then(setTape).catch(() => {}).finally(() => setTapeLoading(false))
              }}
              disabled={tapeLoading}
              className="flex items-center gap-1 text-gray-400 hover:text-white disabled:opacity-40"
            >
              <RefreshCw size={10} className={tapeLoading ? 'animate-spin' : ''} />
              REFRESH
            </button>
          </div>

          {tape ? (
            <div className="space-y-2 text-xs">
              <div className="flex items-center gap-2 flex-wrap">
                <span className="px-1.5 py-0.5 text-[10px] font-bold border border-[#00f0ff]/40 bg-[#00f0ff]/10 text-[#00f0ff]">
                  {tape.setup_label}
                </span>
                <span className="text-[10px] text-gray-400">
                  9 EMA ${tape.ema9.toFixed(2)} ({tape.dist_to_ema9_pct >= 0 ? '+' : ''}{tape.dist_to_ema9_pct.toFixed(1)}%)
                </span>
                <span className="text-[10px] text-amber-300">
                  Psych ${tape.psych_wall.toFixed(2)} (+{tape.dist_to_psych_cents}¢)
                </span>
              </div>
              <p className="text-gray-200 leading-relaxed">{tape.callout}</p>
              <div className="px-2.5 py-1.5 bg-emerald-950/25 border border-[#00ff00]/30 text-[#00ff00] text-[11px]">
                <strong>PLAY:</strong> {tape.actionable_play}
              </div>
            </div>
          ) : tapeLoading ? (
            <div className="flex items-center gap-2 text-xs text-gray-500 py-2">
              <Loader2 size={12} className="animate-spin" /> Reading 1m tape…
            </div>
          ) : (
            <p className="text-[11px] text-gray-500">Tape Coach unavailable.</p>
          )}
        </section>

        {/* 4. Cached / Inline Go/No-Go AI Trade Plan Card */}
        <section className="border border-[#222933] bg-[#0b0f16] p-3 space-y-2.5">
          <div className="flex items-center justify-between text-[10px] uppercase tracking-wider">
            <span className="flex items-center gap-1.5 font-bold text-[#00ff00]">
              <Zap size={12} /> Go/No-Go AI Trade Plan
            </span>
            <button
              onClick={() => handleStreamPlanInDrawer(!!plan)}
              disabled={planStreaming}
              className="flex items-center gap-1 px-2 py-0.5 border border-[#00ff00]/40 bg-emerald-950/30 text-[#00ff00] hover:bg-emerald-950/60 disabled:opacity-40 font-bold"
            >
              {planStreaming ? <Loader2 size={10} className="animate-spin" /> : <Zap size={10} />}
              {plan ? 'RE-RUN' : 'GENERATE'}
            </button>
          </div>

          {planStreaming && (
            <div className="flex items-center gap-2 text-[11px] text-[#00ff00] py-2">
              <Loader2 size={12} className="animate-spin" />
              <span>{planStatus || 'Synthesizing Trade Plan…'}</span>
            </div>
          )}

          {planError && !planStreaming && (
            <div className="flex items-center gap-2 text-[11px] text-[#ff003c]">
              <AlertTriangle size={12} /> {planError}
            </div>
          )}

          {plan ? (
            <div className="space-y-2 text-xs">
              <div className="flex items-center gap-2 flex-wrap">
                <span className={`px-2 py-0.5 font-black border ${
                  plan.verdict === 'GO' ? 'border-[#00ff00]/40 bg-emerald-500/15 text-[#00ff00]'
                    : plan.verdict === 'NO_GO' ? 'border-[#ff003c]/40 bg-rose-500/15 text-[#ff003c]'
                    : 'border-amber-500/40 bg-amber-500/15 text-amber-300'
                }`}>
                  {plan.verdict}
                </span>
                <span className="px-2 py-0.5 font-bold border border-[#2b323e] text-white">
                  GRADE {plan.setup_grade} ({plan.conviction_score}/100)
                </span>
                <span className="text-[10px] text-[#00f0ff]">{plan.catalyst_tier}</span>
                <span className={`text-[10px] font-bold ${plan.dilution_pipe_risk_score >= 7 ? 'text-[#ff003c]' : 'text-amber-300'}`}>
                  DILUTION {plan.dilution_pipe_risk_score}/10
                </span>
              </div>

              <div className="grid grid-cols-2 gap-1.5 text-[11px]">
                <div className="bg-[#070a0f] border border-[#1e2430] p-1.5">
                  <span className="text-[9px] text-gray-500 block">ENTRY</span>
                  <span className="text-[#00ff00] font-bold">{plan.key_levels.entry_trigger}</span>
                </div>
                <div className="bg-[#070a0f] border border-[#1e2430] p-1.5">
                  <span className="text-[9px] text-gray-500 block">STOP / INVALIDATION</span>
                  <span className="text-[#ff003c] font-bold">{plan.key_levels.stop_loss}</span>
                </div>
              </div>

              <p className="text-[11px] text-gray-300 leading-relaxed">{plan.execution_plan}</p>
              {planMeta?.version && (
                <div className="text-[9px] text-gray-500">
                  Cached Trade Plan v{planMeta.version}
                </div>
              )}
            </div>
          ) : !planStreaming ? (
            <p className="text-[11px] text-gray-500">
              No cached Trade Plan yet. Click <strong>GENERATE</strong> to stream a unified Go/No-Go verdict right here.
            </p>
          ) : null}
        </section>
      </div>
    </aside>
  )
}

'use client'
import { useState, useEffect, useCallback, useRef } from 'react'
import {
  Search, Loader2, AlertCircle, FileText, Zap,
  TrendingUp, ShieldAlert, BarChart3, CalendarDays, Landmark, History, Download,
  type LucideIcon,
} from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import {
  startResearch, startRiskDetection, startCatalystAnalysis, startDeepContext,
  startPipeAnalysis, getJobStatus, streamTradePlan,
  getResearchHistory, getCachedReport, getResearchExportUrl,
  type CachedReport,
} from '@/lib/api'
import FeaturePanel, {
  type FeatureState, EMPTY_FEATURE,
} from '@/components/research/FeaturePanel'
import TradePlanView, {
  type TradePlanViewState, EMPTY_TRADE_PLAN,
} from '@/components/research/TradePlanView'
import { useSharedWebSocket } from '@/components/live-gainers/useAlertStream'

// ── Types ─────────────────────────────────────────────────────────────────────

type Tab = 'trade_plan' | 'report' | 'risk' | 'catalyst' | 'context' | 'pipe' | 'history'

interface MainState {
  jobId:   string | null
  loading: boolean
  report:  string | null
  error:   string | null
  status:  string | null
  model:   string | null
}

// Per-feature cache metadata
interface CacheMeta {
  cachedAt:  string | null
  version:   number | null
  expiresAt: string | null
  cacheId:   number | null
}
const EMPTY_META: CacheMeta = { cachedAt: null, version: null, expiresAt: null, cacheId: null }

const EMPTY_MAIN: MainState = {
  jobId: null, loading: false, report: null, error: null, status: null, model: null,
}

// ── WebSocket-driven job watcher (replaces 2.5s DB polling storm) ──────────────

function useFeatureJob(
  jobId: string | null,
  onDone:  (output: string, model: string | null) => void,
  onError: (msg: string) => void,
) {
  const { connected, subscribe } = useSharedWebSocket()
  const onDoneRef = useRef(onDone)
  const onErrorRef = useRef(onError)
  onDoneRef.current = onDone
  onErrorRef.current = onError

  useEffect(() => {
    if (!jobId) return
    let finished = false

    const handleTerminal = (status: string, output?: string | null, model?: string | null) => {
      if (finished) return
      if (status === 'done') {
        finished = true
        onDoneRef.current(output ?? '', model ?? null)
      } else if (status === 'error') {
        finished = true
        onErrorRef.current(output ?? 'Error')
      }
    }

    // 1. Primary path: instant push via shared WebSocket (`llm_job_update`)
    const unsubscribe = subscribe((msg: Record<string, unknown>) => {
      if (msg.type === 'llm_job_update' && msg.job_id === jobId) {
        handleTerminal(
          String(msg.status ?? ''),
          typeof msg.output === 'string' ? msg.output : null,
          typeof msg.model_used === 'string' ? msg.model_used : null,
        )
      }
    })

    // 2. One-shot check in case job finished before WS listener mounted
    getJobStatus(jobId)
      .then(job => handleTerminal(job.status, job.output, job.model_used))
      .catch(() => {})

    // 3. Fallback poll ONLY when WebSocket is disconnected
    let fallbackTimer: ReturnType<typeof setInterval> | null = null
    if (!connected) {
      fallbackTimer = setInterval(async () => {
        if (finished) return
        try {
          const job = await getJobStatus(jobId)
          handleTerminal(job.status, job.output, job.model_used)
        } catch { /* retry next tick */ }
      }, 6000)
    }

    return () => {
      unsubscribe()
      if (fallbackTimer) clearInterval(fallbackTimer)
    }
  }, [jobId, connected, subscribe])
}

// ── Tab config ────────────────────────────────────────────────────────────────

const TABS: { id: Tab; label: string; icon: LucideIcon }[] = [
  { id: 'trade_plan', label: 'AI Trade Plan', icon: Zap },
  { id: 'report',     label: 'Full Report',   icon: FileText },
  { id: 'risk',       label: 'Risk',          icon: ShieldAlert },
  { id: 'catalyst',   label: 'Catalyst',      icon: TrendingUp },
  { id: 'context',    label: 'Context',       icon: BarChart3 },
  { id: 'pipe',       label: 'PIPE',          icon: Landmark },
  { id: 'history',    label: 'History',       icon: History },
]

// ── Page ──────────────────────────────────────────────────────────────────────

export default function ResearchPage() {
  const [ticker, setTicker] = useState('')
  const [date, setDate]     = useState('')
  const [activeTab, setActiveTab] = useState<Tab>('trade_plan')

  // Unified 1-Click SSE Trade Plan state
  const [tradePlan, setTradePlan] = useState<TradePlanViewState>(EMPTY_TRADE_PLAN)
  const abortRef = useRef<AbortController | null>(null)

  // Legacy on-demand report & sub-feature states
  const [main, setMain]         = useState<MainState>(EMPTY_MAIN)
  const [risk, setRisk]         = useState<FeatureState>(EMPTY_FEATURE)
  const [catalyst, setCatalyst] = useState<FeatureState>(EMPTY_FEATURE)
  const [context, setContext]   = useState<FeatureState>(EMPTY_FEATURE)
  const [pipe, setPipe]         = useState<FeatureState>(EMPTY_FEATURE)

  // Cache metadata per feature
  const [riskMeta, setRiskMeta]         = useState<CacheMeta>(EMPTY_META)
  const [catalystMeta, setCatalystMeta] = useState<CacheMeta>(EMPTY_META)
  const [contextMeta, setContextMeta]   = useState<CacheMeta>(EMPTY_META)

  // History tab
  const [historyItems, setHistoryItems]     = useState<CachedReport[]>([])
  const [historyLoading, setHistoryLoading] = useState(false)
  const [expandedReport, setExpandedReport] = useState<CachedReport | null>(null)

  // Clean up any in-flight SSE stream on unmount
  useEffect(() => {
    return () => { abortRef.current?.abort() }
  }, [])

  // ── WebSocket job listeners for on-demand legacy panels ───────────────────

  useFeatureJob(
    main.jobId,
    (output, model) => setMain(s => ({ ...s, loading: false, report: output, model, jobId: null })),
    (msg)           => setMain(s => ({ ...s, loading: false, error: msg, jobId: null })),
  )
  useFeatureJob(
    risk.jobId,
    (output) => setRisk(s => ({ ...s, loading: false, report: output, jobId: null })),
    (msg)    => setRisk(s => ({ ...s, loading: false, error: msg, jobId: null })),
  )
  useFeatureJob(
    catalyst.jobId,
    (output) => setCatalyst(s => ({ ...s, loading: false, report: output, jobId: null })),
    (msg)    => setCatalyst(s => ({ ...s, loading: false, error: msg, jobId: null })),
  )
  useFeatureJob(
    context.jobId,
    (output) => setContext(s => ({ ...s, loading: false, report: output, jobId: null })),
    (msg)    => setContext(s => ({ ...s, loading: false, error: msg, jobId: null })),
  )
  useFeatureJob(
    pipe.jobId,
    (output) => setPipe(s => ({ ...s, loading: false, report: output, jobId: null })),
    (msg)    => setPipe(s => ({ ...s, loading: false, error: msg, jobId: null })),
  )

  // ── Unified 1-Click Streaming Trade Plan ──────────────────────────────────

  const runTradePlan = useCallback(async (symInput?: string, force = false) => {
    const sym = (symInput ?? ticker).trim().toUpperCase()
    if (!sym) return

    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller

    setActiveTab('trade_plan')
    setTradePlan({
      ...EMPTY_TRADE_PLAN,
      streaming: true,
      status: `Starting live AI Trade Plan stream for ${sym}…`,
    })

    try {
      await streamTradePlan(
        sym,
        { date: date || undefined, force, signal: controller.signal },
        {
          onStatus: (_stage, message) => {
            setTradePlan(s => ({ ...s, status: message }))
          },
          onChart: (chartUrl) => {
            setTradePlan(s => ({ ...s, chartUrl }))
          },
          onToken: (text) => {
            setTradePlan(s => ({ ...s, streamedText: s.streamedText + text }))
          },
          onPlan: (payload) => {
            setTradePlan(s => ({
              ...s,
              streaming: false,
              plan: payload.plan,
              markdown: payload.markdown,
              chartUrl: payload.chart_url ?? s.chartUrl,
              model: payload.model_used ?? null,
              cached: payload.cached,
              version: payload.version ?? null,
              cacheId: payload.cache_id ?? null,
              createdAt: payload.created_at ?? null,
            }))
          },
          onError: (message) => {
            setTradePlan(s => ({ ...s, streaming: false, error: message }))
          },
          onDone: () => {
            setTradePlan(s => ({ ...s, streaming: false }))
          },
        },
      )
    } catch (err) {
      if ((err as Error)?.name === 'AbortError') return
      setTradePlan(s => ({
        ...s,
        streaming: false,
        error: (err as Error)?.message ?? 'Failed to stream AI Trade Plan',
      }))
    }
  }, [ticker, date])

  // Pre-fill from URL query parameters (?ticker=XYZ&date=YYYY-MM-DD&autorun=1)
  const autoRanRef = useRef(false)
  useEffect(() => {
    if (typeof window === 'undefined') return
    const params = new URLSearchParams(window.location.search)
    const t = params.get('ticker')?.trim().toUpperCase()
    const d = params.get('date')?.trim()
    const autorun = params.get('autorun') === '1'
    if (t) setTicker(t)
    if (d) setDate(d)
    if (t && autorun && !autoRanRef.current) {
      autoRanRef.current = true
      setTimeout(() => {
        runTradePlan(t, false)
      }, 0)
    }
  }, [runTradePlan])

  // ── On-demand legacy individual features ──────────────────────────────────

  const applyFeatureRes = (
    res: Awaited<ReturnType<typeof startRiskDetection>>,
    setState: typeof setRisk,
    setMeta: typeof setRiskMeta,
    errMsg: string,
  ) => {
    if ('cached' in res && res.cached) {
      setState({ ...EMPTY_FEATURE, loading: false, report: res.report })
      setMeta({ cachedAt: res.created_at, version: res.version, expiresAt: null, cacheId: null })
    } else if ('job_id' in res) {
      setState(s => ({ ...s, jobId: res.job_id }))
    } else {
      setState({ ...EMPTY_FEATURE, error: errMsg })
    }
  }

  const runMainReport = useCallback(async (force = false) => {
    const sym = ticker.trim().toUpperCase()
    if (!sym) return
    setMain({ ...EMPTY_MAIN, loading: true, status: 'Running deep forensic research…' })
    try {
      const r = await startResearch(sym, date || undefined, force)
      if ('cached' in r && r.cached) setMain({ ...EMPTY_MAIN, loading: false, report: r.report })
      else if ('job_id' in r) setMain(s => ({ ...s, jobId: r.job_id, status: 'AI Analyst is investigating…' }))
    } catch {
      setMain({ ...EMPTY_MAIN, error: 'Failed to start main report' })
    }
  }, [ticker, date])

  const runRisk = useCallback(async (force = false) => {
    const sym = ticker.trim().toUpperCase()
    if (!sym) return
    setRisk({ ...EMPTY_FEATURE, loading: true, status: 'Scanning SEC filings & corporate actions…' })
    setRiskMeta(EMPTY_META)
    try {
      const res = await startRiskDetection(sym, force)
      applyFeatureRes(res, setRisk, setRiskMeta, 'Failed to start risk analysis')
    } catch (e) {
      const err = e as { response?: { data?: { error?: string } } }
      setRisk({ ...EMPTY_FEATURE, error: err.response?.data?.error ?? 'Failed to start risk analysis' })
    }
  }, [ticker])

  const runCatalyst = useCallback(async (force = false) => {
    const sym = ticker.trim().toUpperCase()
    if (!sym) return
    setCatalyst({ ...EMPTY_FEATURE, loading: true, status: 'Parsing news & regulatory events…' })
    setCatalystMeta(EMPTY_META)
    try {
      const res = await startCatalystAnalysis(sym, date || undefined, force)
      applyFeatureRes(res, setCatalyst, setCatalystMeta, 'Failed to start catalyst analysis')
    } catch (e) {
      const err = e as { response?: { data?: { error?: string } } }
      setCatalyst({ ...EMPTY_FEATURE, error: err.response?.data?.error ?? 'Failed to start catalyst analysis' })
    }
  }, [ticker, date])

  const runContext = useCallback(async (force = false) => {
    const sym = ticker.trim().toUpperCase()
    if (!sym) return
    setContext({ ...EMPTY_FEATURE, loading: true, status: 'Building multi-timeframe technical picture…' })
    setContextMeta(EMPTY_META)
    try {
      const res = await startDeepContext(sym, force)
      applyFeatureRes(res, setContext, setContextMeta, 'Failed to start deep context')
    } catch (e) {
      const err = e as { response?: { data?: { error?: string } } }
      setContext({ ...EMPTY_FEATURE, error: err.response?.data?.error ?? 'Failed to start deep context' })
    }
  }, [ticker])

  const runPipe = useCallback(async () => {
    const sym = ticker.trim().toUpperCase()
    if (!sym) return
    setPipe({ ...EMPTY_FEATURE, loading: true, status: 'Scanning SEC 8-K filings for PIPE signals…' })
    try {
      const res = await startPipeAnalysis(sym, date || undefined)
      if ('job_id' in res) setPipe(s => ({ ...s, jobId: res.job_id }))
    } catch (e) {
      const err = e as { response?: { data?: { error?: string } } }
      setPipe({ ...EMPTY_FEATURE, error: err.response?.data?.error ?? 'Failed to start PIPE analysis' })
    }
  }, [ticker, date])

  // ── History tab loader ────────────────────────────────────────────────────
  const loadHistory = useCallback(async () => {
    const sym = ticker.trim().toUpperCase()
    if (!sym) return
    setHistoryLoading(true)
    try {
      const items = await getResearchHistory(sym)
      setHistoryItems(items)
    } catch { /* silent */ } finally {
      setHistoryLoading(false)
    }
  }, [ticker])

  useEffect(() => {
    if (activeTab === 'history' && ticker) loadHistory()
  }, [activeTab, ticker, loadHistory])

  // ── 1-Click Submit: runs Unified Live-Streaming AI Trade Plan ────────────

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault()
    const sym = ticker.trim().toUpperCase()
    if (!sym) return
    setTicker(sym)
    // Reset legacy panels so stale previous-ticker reports aren't shown
    setMain(EMPTY_MAIN)
    setRisk(EMPTY_FEATURE)
    setCatalyst(EMPTY_FEATURE)
    setContext(EMPTY_FEATURE)
    setPipe(EMPTY_FEATURE)
    setRiskMeta(EMPTY_META); setCatalystMeta(EMPTY_META); setContextMeta(EMPTY_META)
    await runTradePlan(sym, false)
  }

  const anyActive = tradePlan.streaming || main.loading || risk.loading || catalyst.loading || context.loading || pipe.loading
  const anyReport = !!(tradePlan.plan || tradePlan.streamedText || tradePlan.error || main.report || risk.report || catalyst.report || context.report || pipe.report)

  return (
    <div className="space-y-2 p-0">

      {/* Header */}
      <div className="flex items-center justify-between px-3 py-2 bg-[#050505] border border-[#262626]">
        <div>
          <h1 className="font-mono text-sm font-bold text-white uppercase flex items-center gap-1.5">
            <Search size={14} className="text-[#00f0ff]" />
            AI Trade Plan &amp; Deep Research
          </h1>
          <p className="font-mono text-[10px] text-gray-500 mt-0.5">
            1-click streaming Go/No-Go Trade Plan synthesizing Risk, Catalyst, Context, PIPE &amp; Chart Vision
          </p>
        </div>
      </div>

      {/* Search Bar */}
      <form onSubmit={handleSearch}>
        <div className="flex items-center gap-1.5 px-3 py-2 bg-[#0a0a0a] border border-[#262626]">
          <input
            id="research-ticker-input"
            type="text"
            value={ticker}
            onChange={(e) => setTicker(e.target.value.toUpperCase())}
            placeholder="TICKER (e.g. NVDA, TSLA, GME)"
            className="flex-1 bg-black border border-[#262626] text-white font-mono text-sm px-3 py-2 focus:outline-none focus:border-[#00ff00] rounded-none [color-scheme:dark] uppercase placeholder:text-gray-700"
            disabled={tradePlan.streaming}
          />

          <div className="relative">
            <CalendarDays size={12} className="absolute left-2 top-1/2 -translate-y-1/2 text-gray-600 pointer-events-none" />
            <input
              id="research-date-input"
              type="date"
              value={date}
              onChange={(e) => setDate(e.target.value)}
              className="bg-black border border-[#262626] text-gray-400 font-mono text-[11px] pl-7 pr-2 py-2 focus:outline-none focus:border-[#00ff00] rounded-none [color-scheme:dark] w-36"
              disabled={tradePlan.streaming}
              title="Optional: anchor analysis to a specific trading date"
            />
          </div>

          <button
            id="research-analyze-btn"
            type="submit"
            disabled={tradePlan.streaming || !ticker}
            className="flex items-center justify-center gap-1.5 px-4 py-2 border border-[#00ff00]/40 bg-emerald-950/20 text-[#00ff00] font-mono text-xs font-bold rounded-none transition-colors hover:bg-emerald-950/40 disabled:opacity-40 disabled:cursor-not-allowed"
          >
            {tradePlan.streaming
              ? <><Loader2 className="animate-spin text-[#00ff00]" size={13} /> STREAMING</>
              : <><Zap size={12} /> GENERATE TRADE PLAN</>}
          </button>
        </div>

        {date && (
          <p className="font-mono text-[10px] text-gray-600 px-3 pt-1">
            Catalyst &amp; chart vision anchored to <span className="text-[#00f0ff] font-mono">{date}</span>
          </p>
        )}
      </form>

      {/* Tabs */}
      {anyReport || anyActive ? (
        <>
          <div className="flex bg-black border-b border-[#262626] overflow-x-auto">
            {TABS.map(({ id, label, icon: Icon }) => {
              const isActive = activeTab === id
              const isLoading =
                id === 'trade_plan' ? tradePlan.streaming :
                id === 'report'     ? main.loading        :
                id === 'risk'       ? risk.loading        :
                id === 'catalyst'   ? catalyst.loading    :
                id === 'context'    ? context.loading     :
                id === 'pipe'       ? pipe.loading        :
                                      false
              const hasReport =
                id === 'trade_plan' ? !!(tradePlan.plan || tradePlan.markdown) :
                id === 'report'     ? !!main.report                            :
                id === 'risk'       ? !!risk.report                            :
                id === 'catalyst'   ? !!catalyst.report                        :
                id === 'context'    ? !!context.report                         :
                id === 'pipe'       ? !!pipe.report                            :
                                      false

              return (
                <button
                  key={id}
                  id={`research-tab-${id}`}
                  onClick={() => setActiveTab(id)}
                  className={
                    isActive
                      ? 'flex items-center gap-1.5 px-4 py-2 text-[11px] font-mono font-bold text-[#00ff00] border-b-2 border-[#00ff00] bg-[#0a0a0a] -mb-px shrink-0'
                      : 'flex items-center gap-1.5 px-4 py-2 text-[11px] font-mono text-gray-500 hover:text-gray-300 transition-colors shrink-0'
                  }
                >
                  {isLoading
                    ? <Loader2 size={12} className="animate-spin text-[#00ff00]" />
                    : <Icon size={12} className={isActive ? 'text-[#00ff00]' : ''} />
                  }
                  <span className="hidden sm:inline">{label}</span>
                  {hasReport && !isLoading && (
                    <span className="w-1 h-1 bg-[#00ff00] rounded-none" />
                  )}
                </button>
              )
            })}
          </div>

          <div>
            {/* Unified AI Trade Plan tab (default) */}
            {activeTab === 'trade_plan' && (
              <TradePlanView
                ticker={ticker}
                state={tradePlan}
                onForceRerun={() => runTradePlan(ticker, true)}
              />
            )}

            {/* Legacy Full Report tab (on-demand) */}
            {activeTab === 'report' && (
              <div>
                {!main.loading && !main.report && !main.error && (
                  <div className="bg-[#050505] border border-[#262626] p-6 text-center space-y-3">
                    <p className="font-mono text-xs text-gray-500">
                      Run standalone Deep Research report for <span className="text-white">{ticker}</span>
                    </p>
                    <button
                      onClick={() => runMainReport(false)}
                      className="px-4 py-1.5 border border-[#00ff00]/40 bg-emerald-950/20 text-[#00ff00] font-mono text-xs font-bold hover:bg-emerald-950/40"
                    >
                      RUN FULL REPORT
                    </button>
                  </div>
                )}
                {main.loading && (
                  <div className="bg-emerald-950/20 border border-[#00ff00]/20 p-8 text-center space-y-3 animate-pulse rounded-none">
                    <Loader2 className="mx-auto text-[#00ff00] animate-spin" size={28} />
                    <p className="font-mono text-sm text-[#00ff00]">{main.status}</p>
                    <p className="font-mono text-[11px] text-gray-500">Checking SEC filings, short interest, and technical levels…</p>
                  </div>
                )}
                {main.error && !main.loading && (
                  <div className="bg-red-950/20 border border-[#ff003c]/20 p-4 flex items-start gap-3 rounded-none">
                    <AlertCircle className="text-[#ff003c] shrink-0" size={16} />
                    <div>
                      <p className="font-mono text-xs font-bold text-[#ff003c]">RESEARCH ERROR</p>
                      <p className="font-mono text-xs text-gray-400 mt-0.5">{main.error}</p>
                    </div>
                  </div>
                )}
                {main.report && !main.loading && (
                  <div className="bg-[#050505] border border-[#262626] rounded-none overflow-hidden">
                    <div className="flex items-center justify-between px-3 py-2 bg-[#0a0a0a] border-b border-[#262626]">
                      <div className="flex items-center gap-2 font-mono text-[11px] font-bold text-[#00ff00] uppercase tracking-wider">
                        <FileText size={12} />
                        ANALYSIS REPORT: {ticker}
                      </div>
                      <div className="font-mono text-[10px] text-gray-500 uppercase tracking-widest">
                        {main.model || 'AI Analyst'}
                      </div>
                    </div>
                    <div className="p-4 font-mono text-xs text-gray-300 leading-relaxed prose-invert">
                      <ReactMarkdown>{main.report}</ReactMarkdown>
                    </div>
                  </div>
                )}
              </div>
            )}

            {activeTab === 'risk' && (
              <FeaturePanel
                title="Risk Detection"
                description="Identifies reverse-splits, toxic financing, shelf registrations, and short interest traps."
                Icon={ShieldAlert}
                accentColor="orange"
                state={risk}
                onTrigger={() => runRisk(!!risk.report)}
                ticker={ticker || null}
                cachedAt={riskMeta.cachedAt}
                version={riskMeta.version}
                expiresAt={riskMeta.expiresAt}
                exportUrl={riskMeta.cacheId ? getResearchExportUrl(riskMeta.cacheId) : null}
              />
            )}

            {activeTab === 'catalyst' && (
              <FeaturePanel
                title="Catalyst Analysis"
                description="Scans recent SEC 8-K filings and news to verify the quality and durability of the move."
                Icon={TrendingUp}
                accentColor="emerald"
                state={catalyst}
                onTrigger={() => runCatalyst(!!catalyst.report)}
                ticker={ticker || null}
                cachedAt={catalystMeta.cachedAt}
                version={catalystMeta.version}
                expiresAt={catalystMeta.expiresAt}
                exportUrl={catalystMeta.cacheId ? getResearchExportUrl(catalystMeta.cacheId) : null}
              />
            )}

            {activeTab === 'context' && (
              <FeaturePanel
                title="Deep Context"
                description="Combines SMA levels, RS vs SPY, options sentiment, and your journal history for a setup score."
                Icon={BarChart3}
                accentColor="blue"
                state={context}
                onTrigger={() => runContext(!!context.report)}
                ticker={ticker || null}
                cachedAt={contextMeta.cachedAt}
                version={contextMeta.version}
                expiresAt={contextMeta.expiresAt}
                exportUrl={contextMeta.cacheId ? getResearchExportUrl(contextMeta.cacheId) : null}
              />
            )}

            {activeTab === 'pipe' && (
              <FeaturePanel
                title="PIPE Detection"
                description="Scans SEC 8-K filings (Items 1.01 & 3.02) for private placement signals and classifies the deal as favorable or toxic."
                Icon={Landmark}
                accentColor="violet"
                state={pipe}
                onTrigger={runPipe}
                ticker={ticker || null}
              />
            )}

            {activeTab === 'history' && (
              <div className="space-y-2 pt-2">
                <div className="flex items-center justify-between px-1">
                  <span className="font-mono text-[10px] text-gray-500 uppercase tracking-wider">
                    Past Reports for <span className="text-white font-mono">{ticker}</span>
                  </span>
                  <button
                    onClick={loadHistory}
                    className="font-mono text-[10px] text-gray-500 hover:text-white transition-colors border border-[#262626] px-2 py-0.5 rounded-none"
                  >
                    REFRESH
                  </button>
                </div>
                {historyLoading ? (
                  <div className="flex items-center justify-center py-12 gap-2 border border-[#262626] bg-[#050505]">
                    <Loader2 size={14} className="animate-spin text-[#00ff00]" />
                    <span className="font-mono text-xs text-gray-500 uppercase tracking-wider">Loading history…</span>
                  </div>
                ) : historyItems.length === 0 ? (
                  <div className="flex flex-col items-center justify-center py-16 gap-2 border border-[#262626] bg-[#050505]">
                    <History size={24} className="text-gray-700" />
                    <p className="font-mono text-xs text-gray-500 uppercase tracking-wider">No cached reports for {ticker}</p>
                  </div>
                ) : (
                  historyItems.map(item => (
                    <div key={item.id} className="bg-[#0a0a0a] border border-[#262626] p-2 space-y-1 hover:border-[#444] transition-colors rounded-none">
                      <div className="flex items-start justify-between gap-4">
                        <div className="space-y-1 flex-1 min-w-0">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="px-2 py-0.5 text-[10px] font-mono font-bold bg-[#111] text-gray-500 border border-[#262626] rounded-none uppercase">
                              {item.report_type.replace('_', ' ')}
                            </span>
                            <span className="px-2 py-0.5 text-[10px] font-mono font-bold bg-[#111] text-gray-500 border border-[#262626] rounded-none">
                              v{item.version}
                            </span>
                            {item.date && (
                              <span className="font-mono text-[10px] text-gray-500">{item.date}</span>
                            )}
                          </div>
                          <p className="font-mono text-[10px] text-gray-500">
                            {new Date(item.created_at).toLocaleString()} · {item.model_used || 'unknown model'}
                          </p>
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0">
                          <button
                            onClick={async () => {
                              if (expandedReport?.id === item.id) { setExpandedReport(null); return }
                              const full = await getCachedReport(item.id)
                              setExpandedReport(full)
                            }}
                            className="font-mono text-[10px] text-[#00f0ff] border border-[#00f0ff]/30 px-1.5 py-0.5 hover:bg-[#00f0ff]/5 transition-colors rounded-none"
                          >
                            {expandedReport?.id === item.id ? 'COLLAPSE' : 'VIEW'}
                          </button>
                          <a
                            href={getResearchExportUrl(item.id)}
                            download
                            className="flex items-center gap-1 font-mono text-[10px] text-gray-400 border border-[#262626] px-1.5 py-0.5 hover:text-white hover:border-[#444] transition-colors rounded-none"
                            title="Download .md"
                          >
                            <Download size={10} />
                          </a>
                        </div>
                      </div>
                      {expandedReport?.id === item.id && expandedReport.output && (
                        <div className="mt-2 pt-2 border-t border-[#262626] font-mono text-xs text-gray-300 leading-relaxed prose-invert">
                          <ReactMarkdown>
                            {(() => {
                              if (item.report_type === 'trade_plan') {
                                try {
                                  const parsed = JSON.parse(expandedReport.output)
                                  return parsed.markdown || expandedReport.output
                                } catch { return expandedReport.output }
                              }
                              return expandedReport.output
                            })()}
                          </ReactMarkdown>
                        </div>
                      )}
                    </div>
                  ))
                )}
              </div>
            )}
          </div>
        </>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2">
          {[
            {
              Icon: Zap,
              color: 'text-[#00ff00]',
              title: 'Unified Go/No-Go Plan',
              desc: 'Setup Grade A–F, Entry/Stop/Targets, and Bull vs Bear invalidation streamed live via SSE.',
            },
            {
              Icon: ShieldAlert,
              color: 'text-amber-400',
              title: 'Dilution & PIPE Audit',
              desc: 'S-3 shelves, 424B5 ATMs, toxic warrants, reverse splits, and 8-K PIPE toxicity scored 0–10.',
            },
            {
              Icon: TrendingUp,
              color: 'text-[#00f0ff]',
              title: 'Catalyst Quality Tier',
              desc: 'News freshness and SEC 8-K item verification separated from no-news pumps.',
            },
            {
              Icon: BarChart3,
              color: 'text-violet-400',
              title: 'Multimodal Chart Vision',
              desc: '4-panel intraday chart synthesized directly alongside technical levels and journal history.',
            },
          ].map(({ Icon, color, title, desc }) => (
            <div key={title} className="bg-[#050505] border border-[#262626] p-3 space-y-2 rounded-none">
              <Icon className={color} size={16} />
              <h3 className="font-mono text-xs font-bold text-white uppercase tracking-wider">{title}</h3>
              <p className="font-mono text-[10px] text-gray-500">{desc}</p>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

'use client'

import {
  AlertCircle,
  CheckCircle2,
  Clock,
  Download,
  Eye,
  Loader2,
  RefreshCw,
  ShieldAlert,
  Target,
  TrendingDown,
  TrendingUp,
  Zap,
} from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import { type TradePlanData, getResearchExportUrl } from '@/lib/api'

export interface TradePlanViewState {
  streaming: boolean
  status: string | null
  streamedText: string
  chartUrl: string | null
  plan: TradePlanData | null
  markdown: string | null
  model: string | null
  cached: boolean
  version: number | null
  cacheId: number | null
  createdAt: string | null
  error: string | null
}

export const EMPTY_TRADE_PLAN: TradePlanViewState = {
  streaming: false,
  status: null,
  streamedText: '',
  chartUrl: null,
  plan: null,
  markdown: null,
  model: null,
  cached: false,
  version: null,
  cacheId: null,
  createdAt: null,
  error: null,
}

const VERDICT_STYLE: Record<string, { label: string; cls: string }> = {
  GO:    { label: 'GO — ACTIONABLE', cls: 'bg-emerald-500/15 text-[#00ff00] border-[#00ff00]/40' },
  WATCH: { label: 'WATCH — WAIT',    cls: 'bg-amber-500/15 text-amber-300 border-amber-500/40' },
  NO_GO: { label: 'NO-GO — AVOID',   cls: 'bg-rose-500/15 text-[#ff003c] border-[#ff003c]/40' },
}

const GRADE_STYLE: Record<string, string> = {
  A: 'text-[#00ff00] border-[#00ff00]/40 bg-emerald-950/30',
  B: 'text-emerald-300 border-emerald-500/30 bg-emerald-950/20',
  C: 'text-amber-300 border-amber-500/30 bg-amber-950/20',
  D: 'text-orange-400 border-orange-500/30 bg-orange-950/20',
  F: 'text-[#ff003c] border-[#ff003c]/40 bg-rose-950/30',
}

function dilutionColor(score: number): string {
  if (score >= 7) return 'text-[#ff003c] bg-rose-500/15 border-rose-500/30'
  if (score >= 4) return 'text-amber-300 bg-amber-500/15 border-amber-500/30'
  return 'text-emerald-300 bg-emerald-500/15 border-emerald-500/30'
}

interface Props {
  ticker: string
  state: TradePlanViewState
  onForceRerun: () => void
}

export default function TradePlanView({ ticker, state, onForceRerun }: Props) {
  const { plan, streaming, status, streamedText, chartUrl, markdown, model, cached, version, cacheId, createdAt, error } = state

  // Strip trailing ```json block during live preview so the trader reads clean prose while streaming
  const displayMarkdown = markdown ?? streamedText.replace(/```json[\s\S]*$/i, '').trim()

  if (error && !streaming) {
    return (
      <div className="bg-red-950/20 border border-[#ff003c]/30 p-4 flex items-start gap-3">
        <AlertCircle className="text-[#ff003c] shrink-0 mt-0.5" size={16} />
        <div className="flex-1">
          <p className="font-mono text-xs font-bold text-[#ff003c]">TRADE PLAN ERROR</p>
          <p className="font-mono text-xs text-gray-400 mt-0.5">{error}</p>
        </div>
        <button
          onClick={onForceRerun}
          className="px-3 py-1 font-mono text-[11px] font-bold border border-[#ff003c]/40 text-[#ff003c] hover:bg-rose-950/30"
        >
          RETRY
        </button>
      </div>
    )
  }

  const verdictStyle = plan ? (VERDICT_STYLE[plan.verdict] ?? VERDICT_STYLE.WATCH) : null

  return (
    <div className="space-y-2.5">
      {/* Streaming status banner */}
      {streaming && (
        <div className="flex items-center justify-between px-3 py-2 bg-emerald-950/20 border border-[#00ff00]/30 font-mono text-xs">
          <div className="flex items-center gap-2 text-[#00ff00]">
            <Loader2 size={14} className="animate-spin" />
            <span>{status || `Streaming AI Trade Plan for ${ticker}…`}</span>
          </div>
          <span className="text-[10px] text-emerald-400/70 uppercase tracking-wider">LIVE SSE STREAM</span>
        </div>
      )}

      {/* Structured Go/No-Go Scorecard (rendered once structured JSON completes) */}
      {plan && verdictStyle && (
        <div className="bg-[#050505] border border-[#262626] p-3 space-y-3">
          {/* Header Verdict Row */}
          <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-[#262626]">
            <div className="flex items-center gap-2 flex-wrap">
              <span className={`px-2.5 py-1 border font-mono text-xs font-black tracking-wider ${verdictStyle.cls}`}>
                {verdictStyle.label}
              </span>
              <span className={`px-2.5 py-1 border font-mono text-xs font-black ${GRADE_STYLE[plan.setup_grade] ?? GRADE_STYLE.C}`}>
                GRADE {plan.setup_grade}
              </span>
              <span className="px-2 py-1 border border-[#262626] bg-[#0a0a0a] font-mono text-[11px] text-gray-300">
                CONVICTION <strong className="text-white">{plan.conviction_score}/100</strong>
              </span>
              <span className="px-2 py-1 border border-[#00f0ff]/30 bg-[#00f0ff]/5 font-mono text-[11px] text-[#00f0ff]">
                <Zap size={10} className="inline mr-1" />
                {plan.catalyst_tier}
              </span>
              <span className={`px-2 py-1 border font-mono text-[11px] font-bold ${dilutionColor(plan.dilution_pipe_risk_score)}`}>
                <ShieldAlert size={10} className="inline mr-1" />
                DILUTION/PIPE {plan.dilution_pipe_risk_score}/10
              </span>
            </div>

            <div className="flex items-center gap-2">
              {cached && createdAt && (
                <span className="flex items-center gap-1 font-mono text-[10px] text-gray-500">
                  <Clock size={10} />
                  CACHED{version ? ` v${version}` : ''}
                </span>
              )}
              {model && (
                <span className="font-mono text-[10px] text-gray-500 uppercase">{model}</span>
              )}
              {cacheId && (
                <a
                  href={getResearchExportUrl(cacheId)}
                  download
                  className="p-1.5 border border-[#262626] text-gray-400 hover:text-white hover:border-[#444]"
                  title="Download Trade Plan"
                >
                  <Download size={12} />
                </a>
              )}
              <button
                onClick={onForceRerun}
                disabled={streaming}
                className="flex items-center gap-1 px-2.5 py-1 border border-[#262626] bg-[#0a0a0a] font-mono text-[10px] font-bold text-gray-300 hover:text-[#00ff00] hover:border-[#00ff00]/40 disabled:opacity-40"
                title="Force fresh multimodal AI Trade Plan"
              >
                <RefreshCw size={10} />
                RE-RUN
              </button>
            </div>
          </div>

          {/* Catalyst + Execution Strip */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-2">
            <div className="bg-[#0a0a0a] border border-[#222] p-2.5">
              <div className="font-mono text-[10px] font-bold text-[#00f0ff] uppercase tracking-wider mb-1">
                Catalyst Assessment
              </div>
              <p className="font-mono text-xs text-gray-300 leading-relaxed">
                {plan.catalyst_summary || 'No catalyst summary provided.'}
              </p>
            </div>
            <div className="bg-[#0a0a0a] border border-[#222] p-2.5">
              <div className="font-mono text-[10px] font-bold text-[#00ff00] uppercase tracking-wider mb-1">
                Execution Posture
              </div>
              <p className="font-mono text-xs text-gray-300 leading-relaxed">
                {plan.execution_plan || 'Review technical levels below.'}
              </p>
            </div>
          </div>

          {/* Key Levels Grid */}
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
            <div className="bg-[#0a0a0a] border border-emerald-500/20 p-2">
              <div className="font-mono text-[10px] text-gray-500 uppercase">Entry Trigger</div>
              <div className="font-mono text-xs font-bold text-[#00ff00] mt-0.5">{plan.key_levels.entry_trigger}</div>
            </div>
            <div className="bg-[#0a0a0a] border border-rose-500/20 p-2">
              <div className="font-mono text-[10px] text-gray-500 uppercase">Stop-Loss</div>
              <div className="font-mono text-xs font-bold text-[#ff003c] mt-0.5">{plan.key_levels.stop_loss}</div>
            </div>
            <div className="bg-[#0a0a0a] border border-amber-500/20 p-2">
              <div className="font-mono text-[10px] text-gray-500 uppercase">Invalidation</div>
              <div className="font-mono text-xs font-bold text-amber-300 mt-0.5">{plan.key_levels.invalidation_level}</div>
            </div>
            <div className="bg-[#0a0a0a] border border-[#262626] p-2">
              <div className="font-mono text-[10px] text-gray-500 uppercase flex items-center gap-1">
                <Target size={10} className="text-[#00f0ff]" /> Targets
              </div>
              <div className="font-mono text-xs font-bold text-[#00f0ff] mt-0.5">
                {plan.key_levels.targets.length ? plan.key_levels.targets.join(' · ') : 'N/A'}
              </div>
            </div>
          </div>

          {/* S/R & VWAP Row */}
          <div className="flex flex-wrap items-center gap-3 px-2.5 py-1.5 bg-[#0a0a0a] border border-[#222] font-mono text-[11px]">
            <span className="text-gray-500">
              SUPPORT:{' '}
              <span className="text-emerald-300">
                {plan.key_levels.support_levels.length ? plan.key_levels.support_levels.join(', ') : '—'}
              </span>
            </span>
            <span className="text-gray-700">|</span>
            <span className="text-gray-500">
              RESISTANCE:{' '}
              <span className="text-rose-300">
                {plan.key_levels.resistance_levels.length ? plan.key_levels.resistance_levels.join(', ') : '—'}
              </span>
            </span>
            <span className="text-gray-700">|</span>
            <span className="text-gray-500">
              VWAP: <span className="text-gray-300">{plan.key_levels.vwap_context}</span>
            </span>
          </div>

          {/* Dilution Flags */}
          {plan.dilution_pipe_flags.length > 0 && (
            <div className="bg-rose-950/15 border border-rose-500/25 p-2.5">
              <div className="font-mono text-[10px] font-bold text-rose-400 uppercase tracking-wider mb-1">
                Dilution / SEC / PIPE Risk Flags
              </div>
              <div className="flex flex-wrap gap-1.5">
                {plan.dilution_pipe_flags.map((flag, i) => (
                  <span key={i} className="px-2 py-0.5 bg-rose-500/10 border border-rose-500/30 font-mono text-[11px] text-rose-300">
                    {flag}
                  </span>
                ))}
              </div>
            </div>
          )}

          {/* Bull Case vs Bear Invalidation */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
            <div className="bg-[#0a0a0a] border border-emerald-500/20 p-2.5">
              <div className="flex items-center gap-1.5 font-mono text-[10px] font-bold text-[#00ff00] uppercase tracking-wider mb-1.5">
                <TrendingUp size={11} /> Bull Drivers
              </div>
              <ul className="space-y-1 font-mono text-xs text-gray-300">
                {(plan.bull_case.length ? plan.bull_case : ['None listed']).map((pt, idx) => (
                  <li key={idx} className="flex items-start gap-1.5">
                    <CheckCircle2 size={11} className="text-emerald-400 shrink-0 mt-0.5" />
                    <span>{pt}</span>
                  </li>
                ))}
              </ul>
            </div>
            <div className="bg-[#0a0a0a] border border-rose-500/20 p-2.5">
              <div className="flex items-center gap-1.5 font-mono text-[10px] font-bold text-[#ff003c] uppercase tracking-wider mb-1.5">
                <TrendingDown size={11} /> Bear / Invalidation
              </div>
              <ul className="space-y-1 font-mono text-xs text-gray-300">
                {(plan.bear_invalidation.length ? plan.bear_invalidation : ['None listed']).map((pt, idx) => (
                  <li key={idx} className="flex items-start gap-1.5">
                    <AlertCircle size={11} className="text-rose-400 shrink-0 mt-0.5" />
                    <span>{pt}</span>
                  </li>
                ))}
              </ul>
            </div>
          </div>
        </div>
      )}

      {/* Multimodal Chart + Vision Notes */}
      {chartUrl && (
        <div className="bg-[#050505] border border-[#262626] p-3 space-y-2">
          <div className="flex items-center justify-between font-mono text-[10px] text-gray-400 uppercase tracking-wider">
            <span className="flex items-center gap-1.5 text-[#00f0ff]">
              <Eye size={11} /> Multimodal Session Chart ({ticker})
            </span>
            {plan?.chart_vision_notes && <span className="text-gray-500">VISION SYNTHESIZED</span>}
          </div>
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src={chartUrl}
            alt={`${ticker} Intraday Session Chart`}
            className="w-full max-h-[420px] object-contain border border-[#1f1f1f] bg-black"
          />
          {plan?.chart_vision_notes && (
            <p className="font-mono text-xs text-gray-300 border-t border-[#222] pt-2">
              {plan.chart_vision_notes}
            </p>
          )}
        </div>
      )}

      {/* Streamed / Final Markdown Trade Plan Body */}
      {(displayMarkdown || streaming) && (
        <div className="bg-[#050505] border border-[#262626] overflow-hidden">
          <div className="flex items-center justify-between px-3 py-2 bg-[#0a0a0a] border-b border-[#262626]">
            <span className="font-mono text-[11px] font-bold text-[#00ff00] uppercase tracking-wider">
              AI TRADE PLAN BRIEFING: {ticker}
            </span>
            <span className="font-mono text-[10px] text-gray-500 uppercase">
              {streaming ? 'STREAMING…' : model || 'UNIFIED PASS'}
            </span>
          </div>
          <div className="p-4 prose prose-invert prose-sm max-w-none font-mono text-xs text-gray-300 leading-relaxed prose-headings:text-white prose-h2:text-sm prose-h2:text-[#00f0ff] prose-strong:text-white">
            {displayMarkdown ? (
              <ReactMarkdown>{displayMarkdown}</ReactMarkdown>
            ) : (
              <span className="text-gray-500">Awaiting first tokens…</span>
            )}
            {streaming && (
              <span className="inline-block w-2 h-3.5 bg-[#00ff00] animate-pulse ml-1 align-middle" />
            )}
          </div>
        </div>
      )}
    </div>
  )
}

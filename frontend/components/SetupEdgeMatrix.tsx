'use client'

import React, { useCallback, useEffect, useState } from 'react'
import { BarChart3, RefreshCw, ShieldAlert } from 'lucide-react'
import { getEdgeMatrix, type EdgeMatrixData } from '@/lib/api'

type SliceTab = 'float_catalyst' | 'rvol' | 'tod'

function fmtPct(v: number | null, signed = false): string {
  if (v == null || Number.isNaN(v)) return '—'
  const sign = signed && v > 0 ? '+' : ''
  return `${sign}${v.toFixed(1)}%`
}

function winRateColor(v: number | null): string {
  if (v == null) return 'text-gray-500'
  if (v >= 60) return 'text-[#00ff00] font-bold'
  if (v >= 45) return 'text-amber-300 font-semibold'
  return 'text-[#ff003c]'
}

export default function SetupEdgeMatrix({ days = 90 }: { days?: number }) {
  const [data, setData] = useState<EdgeMatrixData | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [tab, setTab] = useState<SliceTab>('float_catalyst')

  const load = useCallback(async (force = false) => {
    setLoading(true)
    try {
      const res = await getEdgeMatrix(days, force)
      setData(res)
      setError(null)
    } catch (e) {
      setError((e as Error)?.message ?? 'Failed to load Setup Edge Matrix')
    } finally {
      setLoading(false)
    }
  }, [days])

  useEffect(() => {
    load(false)
  }, [load])

  return (
    <div className="space-y-2.5 font-mono">
      {/* Header + Slice Switcher */}
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-1.5">
          {([
            ['float_catalyst', 'Float × Catalyst'],
            ['rvol', 'By RVOL'],
            ['tod', 'Time of Day'],
          ] as [SliceTab, string][]).map(([key, label]) => (
            <button
              key={key}
              onClick={() => setTab(key)}
              className={`px-2.5 py-1 text-[10px] uppercase tracking-wider border transition-colors ${
                tab === key
                  ? 'border-[#00ff00]/40 bg-emerald-950/30 text-[#00ff00] font-bold'
                  : 'border-[#262626] bg-[#0a0a0a] text-gray-400 hover:text-white'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-2 text-[10px] text-gray-500">
          {data && (
            <span>
              {data.total_samples} setups · {data.days}d window
            </span>
          )}
          <button
            onClick={() => load(true)}
            disabled={loading}
            className="flex items-center gap-1 px-2 py-0.5 border border-[#262626] text-gray-400 hover:text-white disabled:opacity-40"
            title="Refresh Edge Matrix"
          >
            <RefreshCw size={10} className={loading ? 'animate-spin' : ''} />
            REFRESH
          </button>
        </div>
      </div>

      {/* Error */}
      {error && !loading && (
        <div className="p-3 border border-rose-500/30 bg-rose-950/20 text-xs text-rose-300">
          {error}
        </div>
      )}

      {/* Table */}
      {loading && !data ? (
        <div className="h-36 border border-[#1a1a1a] bg-[#070a0f] flex items-center justify-center text-xs text-gray-500">
          Computing closed-loop Setup Edge Matrix…
        </div>
      ) : data ? (
        <div className="overflow-x-auto border border-[#222933] bg-[#070a0f]">
          <table className="w-full text-[11px]">
            <thead className="bg-[#0d1117] border-b border-[#222933] text-[10px] uppercase text-gray-500">
              <tr>
                <th className="py-1.5 px-2.5 text-left">
                  {tab === 'float_catalyst' ? 'Float × Catalyst Tier' : tab === 'rvol' ? 'RVOL Bucket' : 'ET Window'}
                </th>
                <th className="py-1.5 px-2 text-right">Samples</th>
                <th className="py-1.5 px-2 text-right">Win Rate</th>
                <th className="py-1.5 px-2 text-right">Avg 15m MFE</th>
                <th className="py-1.5 px-2 text-right">Avg 15m MAE</th>
                <th className="py-1.5 px-2 text-right">D+1 Cont.</th>
                <th className="py-1.5 px-2.5 text-right">Avg Gap</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#151a22]">
              {tab === 'float_catalyst' &&
                (data.by_float_catalyst.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="py-6 text-center text-gray-600">
                      No joined gainer/catalyst data yet.
                    </td>
                  </tr>
                ) : (
                  data.by_float_catalyst.slice(0, 12).map((row) => (
                    <tr key={`${row.float_category}-${row.catalyst_tier}`} className="hover:bg-[#0f141c]">
                      <td className="py-1.5 px-2.5">
                        <span className="text-white font-bold">{row.float_category}</span>
                        <span className="text-gray-600 mx-1.5">×</span>
                        <span className="text-[#00f0ff]">{row.catalyst_tier}</span>
                      </td>
                      <td className="py-1.5 px-2 text-right text-gray-400">{row.samples}</td>
                      <td className={`py-1.5 px-2 text-right ${winRateColor(row.win_rate_pct)}`}>{fmtPct(row.win_rate_pct)}</td>
                      <td className="py-1.5 px-2 text-right text-emerald-400">{fmtPct(row.avg_mfe_15m_pct, true)}</td>
                      <td className="py-1.5 px-2 text-right text-rose-400">{fmtPct(row.avg_mae_15m_pct, true)}</td>
                      <td className="py-1.5 px-2 text-right text-amber-300">{fmtPct(row.d1_continuation_rate_pct)}</td>
                      <td className="py-1.5 px-2.5 text-right text-gray-300">{fmtPct(row.avg_gap_pct, true)}</td>
                    </tr>
                  ))
                ))}

              {tab === 'rvol' &&
                (data.by_rvol.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="py-6 text-center text-gray-600">
                      No RVOL slice data yet.
                    </td>
                  </tr>
                ) : (
                  data.by_rvol.map((row) => (
                    <tr key={row.rvol_bucket} className="hover:bg-[#0f141c]">
                      <td className="py-1.5 px-2.5 text-white font-bold">{row.rvol_bucket}</td>
                      <td className="py-1.5 px-2 text-right text-gray-400">{row.samples}</td>
                      <td className={`py-1.5 px-2 text-right ${winRateColor(row.win_rate_pct)}`}>{fmtPct(row.win_rate_pct)}</td>
                      <td className="py-1.5 px-2 text-right text-emerald-400">{fmtPct(row.avg_mfe_15m_pct, true)}</td>
                      <td className="py-1.5 px-2 text-right text-rose-400">{fmtPct(row.avg_mae_15m_pct, true)}</td>
                      <td className="py-1.5 px-2 text-right text-amber-300">{fmtPct(row.d1_continuation_rate_pct)}</td>
                      <td className="py-1.5 px-2.5 text-right text-gray-300">{fmtPct(row.avg_gap_pct, true)}</td>
                    </tr>
                  ))
                ))}

              {tab === 'tod' &&
                (data.by_time_of_day.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="py-6 text-center text-gray-600">
                      No time-of-day alert samples in window.
                    </td>
                  </tr>
                ) : (
                  data.by_time_of_day.map((row) => (
                    <tr key={row.time_of_day} className="hover:bg-[#0f141c]">
                      <td className="py-1.5 px-2.5 text-white font-bold">{row.time_of_day}</td>
                      <td className="py-1.5 px-2 text-right text-gray-400">{row.samples}</td>
                      <td className={`py-1.5 px-2 text-right ${winRateColor(row.win_rate_pct)}`}>{fmtPct(row.win_rate_pct)}</td>
                      <td className="py-1.5 px-2 text-right text-emerald-400">{fmtPct(row.avg_mfe_15m_pct, true)}</td>
                      <td className="py-1.5 px-2 text-right text-rose-400">{fmtPct(row.avg_mae_15m_pct, true)}</td>
                      <td className="py-1.5 px-2 text-right text-amber-300">{fmtPct(row.d1_continuation_rate_pct)}</td>
                      <td className="py-1.5 px-2.5 text-right text-gray-300">{fmtPct(row.avg_gap_pct, true)}</td>
                    </tr>
                  ))
                ))}
            </tbody>
          </table>
        </div>
      ) : null}

      {/* Active Journal Reflection Guardrails (injected into AI prompts) */}
      {data && data.recent_reflections.length > 0 && (
        <div className="px-3 py-2 bg-[#0a0d12] border border-[#222933] flex items-start gap-2 text-[10px] text-gray-400">
          <BarChart3 size={12} className="text-[#00f0ff] shrink-0 mt-0.5" />
          <div className="space-y-0.5 min-w-0">
            <span className="text-[#00f0ff] font-bold uppercase tracking-wider">
              AI Grounded Memory Active (injected into Trade Plan &amp; Tape Coach):
            </span>
            {data.recent_reflections.slice(0, 2).map((ref) => (
              <div key={ref.date} className="truncate text-gray-300">
                <span className="text-gray-500">[{ref.date}]</span>{' '}
                {ref.lessons_json?.avoid_sectors?.length ? (
                  <span className="text-amber-300 mr-2">
                    <ShieldAlert size={9} className="inline mr-0.5" />
                    Avoid: {ref.lessons_json.avoid_sectors.join(', ')}
                  </span>
                ) : null}
                {ref.reflection_text}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

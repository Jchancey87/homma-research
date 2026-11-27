'use client'

import React, { useEffect, useMemo, useState } from 'react'
import { getHeatmap } from '@/lib/api'
import { RefreshCw } from 'lucide-react'

type View = 'float_rvol' | 'sector'

interface HeatmapTrace {
  type?: string
  z?: (number | null)[][]
  x?: (string | number)[]
  y?: string[]
  text?: string[][] | string[]
  hovertext?: string[]
  marker?: { color?: string[] }
}

type HeatmapSpec = { data: HeatmapTrace[]; layout?: Record<string, unknown> } | null

interface Props {
  /** Pre-fetched spec from a server component. Only used for float_rvol view with no period. */
  spec?: HeatmapSpec
  /** If provided, component manages its own fetch with this period. */
  period?: string
  height?: number
  /** Whether to show the view tab switcher inside the component. Default true. */
  showTabs?: boolean
  date?: string
  minGap?: number
  maxFloat?: number
  minRvol?: number
  sector?: string
}

const VIEW_TABS: { key: View; label: string }[] = [
  { key: 'float_rvol', label: 'Float × RVOL' },
  { key: 'sector',     label: 'By Sector' },
]

// Emerald gradient stops matching backend heatmap_service.py palette
const EMERALD_STOPS: [number, [number, number, number]][] = [
  [0.00, [15, 32, 39]],
  [0.25, [26, 58, 74]],
  [0.50, [26, 92, 78]],
  [0.75, [22, 160, 133]],
  [1.00, [34, 211, 167]],
]

function ratioToEmerald(ratio: number): string {
  const clamped = Math.max(0, Math.min(1, ratio))
  for (let i = 0; i < EMERALD_STOPS.length - 1; i++) {
    const [loR, loC] = EMERALD_STOPS[i]
    const [hiR, hiC] = EMERALD_STOPS[i + 1]
    if (clamped <= hiR) {
      const t = (clamped - loR) / (hiR - loR)
      const r = Math.round(loC[0] + t * (hiC[0] - loC[0]))
      const g = Math.round(loC[1] + t * (hiC[1] - loC[1]))
      const b = Math.round(loC[2] + t * (hiC[2] - loC[2]))
      return `rgba(${r}, ${g}, ${b}, 0.88)`
    }
  }
  return 'rgba(34, 211, 167, 0.88)'
}

function parseSamplesFromHtml(html?: string): number | null {
  if (!html) return null
  const m = html.match(/Samples:<\/b>\s*(\d+)|Samples:\s*(\d+)/i)
  if (!m) return null
  return Number(m[1] ?? m[2])
}

export default function HeatMap({
  spec: initialSpec,
  period,
  height = 320,
  showTabs = true,
  date,
  minGap,
  maxFloat,
  minRvol,
  sector,
}: Props) {
  const clientManaged = period !== undefined || date !== undefined

  const [view, setView] = useState<View>('float_rvol')
  const [spec, setSpec] = useState<HeatmapSpec>(initialSpec ?? null)
  const [loading, setLoading] = useState(clientManaged)
  const [hoveredCell, setHoveredCell] = useState<{
    title: string
    subtitle?: string
    avgGap: number
    samples: number | null
  } | null>(null)

  useEffect(() => {
    if (!clientManaged && view === 'float_rvol') return
    let cancelled = false
    setLoading(true)
    getHeatmap({
      period: period === 'all' ? undefined : period,
      view: view === 'sector' ? 'sector' : undefined,
      date,
      min_gap: minGap,
      max_float: maxFloat,
      min_rvol: minRvol,
      sector,
    })
      .then((s) => {
        if (!cancelled) setSpec(s as HeatmapSpec)
      })
      .catch(() => {})
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [period, view, clientManaged, date, minGap, maxFloat, minRvol, sector])

  const trace = spec?.data?.[0]

  // Extract Float x RVOL matrix
  const matrixData = useMemo(() => {
    if (!trace || trace.type === 'bar') return null
    const xLabels = (trace.x ?? []).map(String)
    const yLabels = (trace.y ?? []).map(String)
    const z = trace.z ?? []
    const textGrid = Array.isArray(trace.text) && Array.isArray(trace.text[0]) ? (trace.text as string[][]) : []
    const numericVals = z.flat().filter((v): v is number => typeof v === 'number' && !Number.isNaN(v))
    if (!numericVals.length) return null
    const minVal = Math.min(...numericVals)
    const maxVal = Math.max(...numericVals)
    return { xLabels, yLabels, z, textGrid, minVal, maxVal }
  }, [trace])

  // Extract Sector bar rows (highest avg gap first)
  const sectorRows = useMemo(() => {
    if (!trace || trace.type !== 'bar') return null
    const gaps = (trace.x ?? []).map(Number)
    const labels = (trace.y ?? []).map(String)
    const colors = trace.marker?.color ?? []
    const hovers = trace.hovertext ?? []
    if (!labels.length) return null
    const maxGap = Math.max(...gaps, 1)
    return labels
      .map((label, i) => ({
        sector: label,
        avgGap: gaps[i] ?? 0,
        color: colors[i] ?? ratioToEmerald((gaps[i] ?? 0) / maxGap),
        samples: parseSamplesFromHtml(hovers[i]),
      }))
      .sort((a, b) => b.avgGap - a.avgGap)
  }, [trace])

  const chartHeight = view === 'sector' ? Math.max(height, 340) : height
  const hasData = view === 'sector' ? Boolean(sectorRows?.length) : Boolean(matrixData)

  return (
    <div className="flex flex-col gap-0">
      {/* View tab switcher + hover readout */}
      {showTabs && (
        <div className="flex items-center justify-between gap-2 mb-3 flex-wrap">
          <div className="flex items-center gap-1">
            {VIEW_TABS.map(({ key, label }) => (
              <button
                key={key}
                id={`heatmap-tab-${key}`}
                onClick={() => {
                  setHoveredCell(null)
                  setView(key)
                }}
                className={`px-3 py-1 rounded-md text-xs font-medium transition-colors ${
                  view === key
                    ? 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/30'
                    : 'text-gray-500 hover:text-gray-300 border border-transparent hover:border-gray-700'
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          {hoveredCell && (
            <div className="flex items-center gap-2 px-2.5 py-1 rounded bg-gray-900 border border-emerald-500/30 font-mono text-[11px] text-gray-300">
              <span className="text-white font-bold">{hoveredCell.title}</span>
              {hoveredCell.subtitle && <span className="text-gray-500">{hoveredCell.subtitle}</span>}
              <span className="text-emerald-400 font-bold">+{hoveredCell.avgGap.toFixed(1)}%</span>
              {hoveredCell.samples != null && (
                <span className="text-gray-500">n={hoveredCell.samples}</span>
              )}
            </div>
          )}
        </div>
      )}

      {/* Chart body */}
      {loading ? (
        <div
          className="flex items-center justify-center gap-2 text-gray-600 text-sm rounded-xl border border-gray-800/60"
          style={{ minHeight: chartHeight }}
        >
          <RefreshCw size={14} className="animate-spin" />
          <span>Loading…</span>
        </div>
      ) : !hasData ? (
        <div
          className="flex items-center justify-center rounded-xl border border-gray-800 text-gray-600 text-sm"
          style={{ minHeight: chartHeight }}
        >
          No data for this period yet.
        </div>
      ) : view === 'float_rvol' && matrixData ? (
        <div
          className="flex flex-col justify-between rounded-xl border border-gray-800/70 bg-[#070b0f] p-3"
          style={{ minHeight: chartHeight }}
          data-testid="heatmap-grid"
        >
          <div className="flex gap-2 flex-1 items-stretch">
            {/* Y-axis title */}
            <div className="flex items-center justify-center w-4 shrink-0">
              <span className="-rotate-90 whitespace-nowrap font-mono text-[10px] uppercase tracking-wider text-slate-500">
                RVOL 15m
              </span>
            </div>

            {/* Matrix Grid */}
            <div className="flex-1 flex flex-col justify-between gap-1.5">
              {matrixData.yLabels.map((yLabel, ri) => (
                <div key={yLabel} className="grid grid-cols-[54px_1fr] items-center gap-2 flex-1">
                  <span className="font-mono text-[11px] text-slate-400 text-right pr-1">
                    {yLabel}
                  </span>
                  <div
                    className="grid gap-1.5 h-full"
                    style={{ gridTemplateColumns: `repeat(${matrixData.xLabels.length}, minmax(0, 1fr))` }}
                  >
                    {matrixData.xLabels.map((xLabel, ci) => {
                      const val = matrixData.z[ri]?.[ci]
                      const samples = parseSamplesFromHtml(matrixData.textGrid[ri]?.[ci])
                      const isNull = val == null || Number.isNaN(val)
                      const span = Math.max(0.001, matrixData.maxVal - matrixData.minVal)
                      const ratio = isNull ? 0 : (val - matrixData.minVal) / span
                      const bg = isNull ? 'rgba(15, 23, 32, 0.5)' : ratioToEmerald(ratio)
                      const textCls = !isNull && ratio > 0.65 ? 'text-slate-950 font-black' : 'text-slate-100 font-bold'

                      return (
                        <div
                          key={`${yLabel}-${xLabel}`}
                          onMouseEnter={() =>
                            !isNull &&
                            setHoveredCell({
                              title: `Float ${xLabel} · RVOL ${yLabel}`,
                              avgGap: val,
                              samples,
                            })
                          }
                          onMouseLeave={() => setHoveredCell(null)}
                          style={{ backgroundColor: bg }}
                          className={`rounded-md border border-white/5 flex flex-col items-center justify-center px-1 py-2 min-h-[48px] transition-transform duration-150 ${
                            isNull ? 'opacity-40' : 'hover:scale-[1.02] hover:border-emerald-300/60 cursor-default'
                          }`}
                          title={
                            isNull
                              ? `Float: ${xLabel} | RVOL: ${yLabel} | No data`
                              : `Float: ${xLabel} | RVOL: ${yLabel} | Avg Gap: +${val.toFixed(1)}%${samples != null ? ` | Samples: ${samples}` : ''}`
                          }
                        >
                          {isNull ? (
                            <span className="font-mono text-[10px] text-slate-600">—</span>
                          ) : (
                            <>
                              <span className={`font-mono text-xs leading-tight ${textCls}`}>
                                +{val.toFixed(1)}%
                              </span>
                              {samples != null && (
                                <span
                                  className={`font-mono text-[9px] leading-tight mt-0.5 ${
                                    ratio > 0.65 ? 'text-slate-900/80' : 'text-slate-300/75'
                                  }`}
                                >
                                  n={samples}
                                </span>
                              )}
                            </>
                          )}
                        </div>
                      )
                    })}
                  </div>
                </div>
              ))}

              {/* X-axis tick labels */}
              <div className="grid grid-cols-[54px_1fr] items-center gap-2 pt-1">
                <span />
                <div
                  className="grid gap-1.5 text-center"
                  style={{ gridTemplateColumns: `repeat(${matrixData.xLabels.length}, minmax(0, 1fr))` }}
                >
                  {matrixData.xLabels.map((xLabel) => (
                    <span key={xLabel} className="font-mono text-[11px] text-slate-400">
                      {xLabel}
                    </span>
                  ))}
                </div>
              </div>
            </div>
          </div>

          {/* Footer: X-axis title + SVG Emerald Colorbar Legend */}
          <div className="flex items-center justify-between pt-2.5 mt-2 border-t border-gray-800/60 font-mono text-[10px] text-slate-500">
            <span className="uppercase tracking-wider">Float Size</span>
            <div className="flex items-center gap-2">
              <span>+{matrixData.minVal.toFixed(1)}%</span>
              <svg width="110" height="10" aria-label="Average Gap % color scale" className="rounded overflow-hidden">
                <defs>
                  <linearGradient id="homma-emerald-scale" x1="0%" y1="0%" x2="100%" y2="0%">
                    <stop offset="0%" stopColor="#0f2027" />
                    <stop offset="25%" stopColor="#1a3a4a" />
                    <stop offset="50%" stopColor="#1a5c4e" />
                    <stop offset="75%" stopColor="#16a085" />
                    <stop offset="100%" stopColor="#22d3a7" />
                  </linearGradient>
                </defs>
                <rect x="0" y="0" width="110" height="10" fill="url(#homma-emerald-scale)" />
              </svg>
              <span className="text-emerald-400">+{matrixData.maxVal.toFixed(1)}%</span>
            </div>
          </div>
        </div>
      ) : sectorRows ? (
        <div
          className="rounded-xl border border-gray-800/70 bg-[#070b0f] p-3 space-y-2 overflow-y-auto"
          style={{ minHeight: chartHeight }}
          data-testid="heatmap-sector-bars"
        >
          {(() => {
            const maxGap = Math.max(...sectorRows.map((r) => r.avgGap), 1)
            return sectorRows.map((row) => {
              const widthPct = Math.max(4, Math.min(100, (row.avgGap / maxGap) * 100))
              return (
                <div
                  key={row.sector}
                  onMouseEnter={() =>
                    setHoveredCell({
                      title: row.sector,
                      avgGap: row.avgGap,
                      samples: row.samples,
                    })
                  }
                  onMouseLeave={() => setHoveredCell(null)}
                  className="grid grid-cols-[140px_1fr_64px] items-center gap-2.5 group"
                >
                  <span
                    className="font-mono text-[11px] text-slate-300 truncate text-right group-hover:text-white"
                    title={row.sector}
                  >
                    {row.sector}
                  </span>
                  <div className="h-5 w-full bg-gray-900/80 rounded overflow-hidden border border-white/5">
                    <div
                      className="h-full rounded transition-all duration-300 group-hover:brightness-110"
                      style={{ width: `${widthPct}%`, backgroundColor: row.color }}
                    />
                  </div>
                  <div className="font-mono text-[11px] text-right whitespace-nowrap">
                    <span className="text-emerald-400 font-bold">+{row.avgGap.toFixed(1)}%</span>
                    {row.samples != null && (
                      <span className="text-[9px] text-slate-500 ml-1">({row.samples})</span>
                    )}
                  </div>
                </div>
              )
            })
          })()}
        </div>
      ) : null}
    </div>
  )
}

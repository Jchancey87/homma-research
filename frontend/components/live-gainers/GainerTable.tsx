'use client'

import { useState, Fragment, useEffect, useRef } from 'react'
import { LiveGainerRow } from '@/lib/api'
import { Sparkline } from '@/components/Sparkline'
import { fmtVol } from '@/lib/format'
import { ChevronDown, ChevronUp, Maximize2, ExternalLink, Pin, Info, PanelRightOpen } from 'lucide-react'
import { useTerminalWorkspace } from '@/components/TerminalWorkspaceProvider'
import {
  getRvolBadgeStyle, getRvolColor, getSpreadBadgeStyle,
  getAtrSpreadStyle, getAtrVwapStyle, getZenVStyle,
  getTrendIndicator,
} from './styles'
import {
  GapCell, PriceCell, MetricLabelWithTooltip, SkeletonRows, FloatCellInline,
} from './badges'

// ── Sort header helper ──────────────────────────────────────────────────────

type SortKey = 'rank' | 'ticker' | 'price' | 'change' | 'mom_2m' | 'atr_hod' | 'float' | 'rvol' | 'hod' | 'trend' | 'spark' | 'signal' | 'consec_red' | 'ema9_dist' | 'psych' | 'vol_ratio' | 'micro_rvol' | 'resist'

interface GainerTableProps {
  scannerType?:    'all_live' | 'near_hod' | 'high_rvol'
  gainers:         LiveGainerRow[]
  fullList:        LiveGainerRow[]
  title:           string
  emptyMessage:    string
  onOpenModal:     (g: LiveGainerRow) => void
  handleResearch:  (g: LiveGainerRow) => void
  loading?:        boolean
  defaultSortKey?: SortKey
  defaultSortDir?: 'asc' | 'desc'
  flashingTickers?: Record<string, boolean>
}

export function GainerTable({
  scannerType = 'all_live',
  gainers,
  fullList,
  title,
  emptyMessage,
  onOpenModal,
  handleResearch,
  loading = false,
  defaultSortKey = 'rank',
  defaultSortDir = 'asc',
  flashingTickers = {},
}: GainerTableProps) {
  const { openTickerDrawer } = useTerminalWorkspace()
  const [lockedTicker, setLockedTicker] = useState<string | null>(null)
  const [sortKey, setSortKey] = useState<SortKey>(defaultSortKey)
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>(defaultSortDir)
  const [showSchwabTooltip, setShowSchwabTooltip] = useState(false)
  const [prevRanks, setPrevRanks] = useState<Record<string, number>>({})
  const prevListRef = useRef<LiveGainerRow[]>([])

  useEffect(() => {
    if (fullList && fullList.length > 0) {
      const prevList = prevListRef.current
      if (prevList.length > 0) {
        const oldRanks: Record<string, number> = {}
        prevList.forEach((item, idx) => {
          oldRanks[item.ticker] = idx + 1
        })
        setPrevRanks(oldRanks)
      }
      prevListRef.current = fullList
    }
  }, [fullList])

  useEffect(() => {
    const checkTime = () => {
      try {
        const etStr = new Date().toLocaleString('en-US', { timeZone: 'America/New_York' });
        const etDate = new Date(etStr);
        const hour = etDate.getHours();
        setShowSchwabTooltip(hour >= 4 && hour < 7);
      } catch (e) {
        console.error('Error checking ET time:', e);
      }
    };
    checkTime();
    const interval = setInterval(checkTime, 60_000);
    return () => clearInterval(interval);
  }, []);

  const handleRowClick = (ticker: string) => {
    setLockedTicker(prev => (prev === ticker ? null : ticker))
  }

  const handleSort = (key: SortKey) => {
    if (sortKey === key) {
      setSortDir(prev => (prev === 'asc' ? 'desc' : 'asc'))
    } else {
      setSortKey(key)
      setSortDir('asc')
    }
  }

  // Helper to score trend for sorting
  const getTrendScore = (g: LiveGainerRow) => {
    const lastPrice = g.last_price
    const prevClose = g.prev_close
    const openPrice = g.open_price
    if (lastPrice == null) return 2
    const priceUp = openPrice != null ? lastPrice > openPrice : true
    const changeUp = prevClose != null ? lastPrice > prevClose : true
    if (priceUp && changeUp) return 3
    if (!priceUp && !changeUp) return 1
    return 2
  }

  // Apply sorting
  const sortedGainers = [...gainers].sort((a, b) => {
    let valA: string | number = 0
    let valB: string | number = 0

    switch (sortKey) {
      case 'rank':    valA = fullList.findIndex(x => x.ticker === a.ticker)
                      valB = fullList.findIndex(x => x.ticker === b.ticker); break
      case 'ticker':  valA = a.ticker; valB = b.ticker; break
      case 'price':   valA = a.last_price ?? 0; valB = b.last_price ?? 0; break
      case 'change':  valA = a.gap_pct ?? 0; valB = b.gap_pct ?? 0; break
      case 'mom_2m':  valA = a.mom_2m ?? -9999; valB = b.mom_2m ?? -9999; break
      case 'atr_hod': valA = a.atr_hod ?? 9999; valB = b.atr_hod ?? 9999; break
      case 'rvol':    valA = a.rvol_15m ?? 0; valB = b.rvol_15m ?? 0; break
      case 'hod':     valA = a.high_price ?? 0; valB = b.high_price ?? 0; break
      case 'float':   valA = a.float_shares ?? 0; valB = b.float_shares ?? 0; break
      case 'trend':   valA = getTrendScore(a); valB = getTrendScore(b); break
      case 'spark':   valA = a.gap_pct ?? 0; valB = b.gap_pct ?? 0; break
      case 'signal':  valA = a.rvol_15m ?? 0; valB = b.rvol_15m ?? 0; break
      case 'consec_red': valA = a.consec_red_1m ?? 0; valB = b.consec_red_1m ?? 0; break
      case 'ema9_dist':  valA = a.ema9_dist_pct ?? 9999; valB = b.ema9_dist_pct ?? 9999; break
      case 'psych':      valA = a.psych_dist_cents ?? 9999; valB = b.psych_dist_cents ?? 9999; break
      case 'vol_ratio':  valA = a.volume_ratio ?? 0; valB = b.volume_ratio ?? 0; break
      case 'micro_rvol': valA = a.rvol_1m ?? 0; valB = b.rvol_1m ?? 0; break
      case 'resist':     valA = a.nearest_resistance_dist ?? 9999; valB = b.nearest_resistance_dist ?? 9999; break
    }

    if (valA < valB) return sortDir === 'asc' ? -1 : 1
    if (valA > valB) return sortDir === 'asc' ? 1 : -1
    return 0
  })

  const Th = ({
    col, label, align = 'left', width,
  }: { col: SortKey; label: string; align?: 'left' | 'right' | 'center'; width?: string }) => {
    const isSorted = sortKey === col

    const renderHeaderContent = () => {
      if (col === 'mom_2m' && showSchwabTooltip) {
        return (
          <div className="relative group/tooltip inline-flex items-center gap-0.5">
            <span>{label}</span>
            <Info size={9} className="text-amber-custom hover:text-amber-300 cursor-help shrink-0" />
            <div className="pointer-events-none absolute top-full right-0 mt-1 hidden group-hover/tooltip:block bg-panel border border-border-subtle text-text-primary text-[10px] font-medium py-1 px-2 shadow-2xl w-56 leading-normal z-50 normal-case font-sans text-left">
              Schwab API does not return today&apos;s pre-market minute bars between 4:00 AM and 7:00 AM ET. Momentum calculations will start updating after 7:00 AM ET.
              <span className="absolute bottom-full right-2 border-4 border-transparent border-b-panel" />
            </div>
          </div>
        )
      }
      return <span>{label}</span>
    }

    return (
      <th
        className={`py-[4px] px-1.5 font-bold text-[10px] uppercase tracking-normal text-text-muted cursor-pointer select-none hover:text-text-primary transition-colors group/th ${width || ''} ${
          align === 'right' ? 'text-right' : align === 'center' ? 'text-center' : 'text-left'
        } ${isSorted ? 'text-text-primary' : ''}`}
        onClick={() => handleSort(col)}
      >
        <div className={`inline-flex items-center gap-0.5 ${align === 'right' ? 'justify-end w-full' : align === 'center' ? 'justify-center w-full' : ''}`}>
          {renderHeaderContent()}
          <span className={`text-[10px] transition-opacity ${isSorted ? 'opacity-100 text-info-custom' : 'opacity-0 group-hover/th:opacity-50'}`}>
            {isSorted ? (sortDir === 'asc' ? <ChevronUp size={10} /> : <ChevronDown size={10} />) : <ChevronDown size={10} />}
          </span>
        </div>
      </th>
    )
  }

  const colSpanCount = 9

  return (
    <div className="bg-panel border border-border-subtle p-2.5 space-y-2.5">
      <h3 className="text-[11px] font-bold text-text-secondary tracking-wide uppercase border-b border-border-subtle pb-1.5 flex items-center justify-between select-none h-[24px]">
        <div className="flex items-center gap-1.5">
          <span className="w-1.5 h-1.5 bg-green-custom animate-pulse shrink-0" />
          <span>{title}</span>
        </div>
        {!loading && (
          <span className="text-[9px] text-text-muted font-mono font-medium lowercase">
            {gainers.length} runners
          </span>
        )}
      </h3>

      <div className="overflow-x-auto overflow-y-auto h-[320px] scrollbar-thin">
        <table className="w-full text-xs table-fixed min-w-[580px]">
          <thead className="bg-[#12161c] border-b border-[#2b323e]">
            <tr className="text-left text-xs text-text-muted">
              <Th col="rank" label="Rk" align="right" width="w-[5%]" />
              <Th col="ticker" label="Ticker" width="w-[14%]" />
              <Th col="price"  label="Price"   align="right" width="w-[11%]" />
              <Th col="change" label="Chg(%)" align="right" width="w-[11%]" />
              <Th col="trend"  label="Tr"    align="center" width="w-[6%]" />
              <Th col="float"  label="Float"   align="right" width="w-[13%]" />
              {scannerType === 'all_live' && (
                <>
                  <Th col="resist" label="Space" align="right" width="w-[12%]" />
                  <Th col="spark"  label="Spark"   align="center" width="w-[12%]" />
                  <Th col="signal" label="Catalyst" align="left" width="w-[16%]" />
                </>
              )}
              {scannerType === 'near_hod' && (
                <>
                  <Th col="consec_red" label="PB" align="center" width="w-[10%]" />
                  <Th col="ema9_dist"  label="EMA9 Dist" align="right" width="w-[14%]" />
                  <Th col="psych"      label="Psych Dist" align="right" width="w-[16%]" />
                </>
              )}
              {scannerType === 'high_rvol' && (
                <>
                  <Th col="rvol"      label="RVOL"    align="right" width="w-[10%]" />
                  <Th col="vol_ratio" label="Vol Ratio" align="right" width="w-[14%]" />
                  <Th col="micro_rvol" label="10m RVOL" align="right" width="w-[16%]" />
                </>
              )}
            </tr>
          </thead>
          <tbody className="divide-y divide-[#1e222a]/50">
            {loading ? (
              <SkeletonRows cols={colSpanCount} />
            ) : sortedGainers.length === 0 ? (
              <tr>
                <td colSpan={colSpanCount} className="py-8 text-center text-text-muted text-xs">
                  {emptyMessage}
                </td>
              </tr>
            ) : (
              sortedGainers.map((g) => {
                const originalRank = fullList.findIndex(x => x.ticker === g.ticker) + 1
                const isExpanded = lockedTicker === g.ticker

                // Actionability Status Badge Calculations
                const playStatus = computePlayStatus(g.rvol_15m, g.mom_2m)
                const hodStatus  = computeHodStatus(g.last_price, g.high_price)
                const vwapStatus = computeVwapStatus(g.atr_vwap)
                const consolStatus = computeConsolStatus(g.zen_v, g.mom_2m)

                const spreadCents = g.ask != null && g.bid != null ? `${((g.ask - g.bid) * 100).toFixed(1)}c` : null
                const spreadPctStyle = getSpreadBadgeStyle(g.spread_pct)
                const spreadFormatted = spreadCents && spreadPctStyle.label !== '—'
                  ? `${spreadCents} (${spreadPctStyle.label})`
                  : spreadCents || (spreadPctStyle.label !== '—' ? spreadPctStyle.label : null)

                const formattedTradeTime = g.trade_time
                  ? new Date(g.trade_time).toLocaleTimeString('en-US', {
                      timeZone: 'America/New_York',
                      hour12: false,
                    }) + ' EST'
                  : null

                const sparklinePoints =
                  (g.sparkline_1h && g.sparkline_1h.length > 1)
                    ? g.sparkline_1h
                    : ((g.sparkline_intraday && g.sparkline_intraday.length > 1) ? g.sparkline_intraday : g.sparkline_5d)

                const isFlashing = !!flashingTickers[g.ticker]
                const prevRank = prevRanks[g.ticker]
                const rankChange = prevRank !== undefined ? prevRank - originalRank : 0

                return (
                  <Fragment key={g.ticker}>
                    <tr
                      style={
                        isFlashing
                          ? { backgroundColor: 'rgba(244, 184, 74, 0.15)', transition: 'none' }
                          : { transition: 'background-color 1s ease-out' }
                      }
                      className={`hover:bg-hover transition-all duration-75 border-b border-[#1A202C]/20 cursor-pointer ${
                        isExpanded ? 'bg-hover/80 border-l-2 border-l-info-custom font-semibold' : 'even:bg-[#0A0B0D]/30'
                      }`}
                      onClick={() => handleRowClick(g.ticker)}
                    >
                      {/* 1. Rank */}
                      <td className="py-[3px] pr-2 font-bold text-text-secondary text-[12px] font-tabular select-none text-right" style={{ fontVariantNumeric: 'tabular-nums lining-nums' }}>
                        {originalRank}
                      </td>

                      {/* 2. Ticker with inline badging and company name hover box */}
                      <td className="py-[3px] px-1.5 font-tabular text-[12px]">
                        <div className="flex items-center gap-1.5">
                          <div className="relative group/ticker inline-flex items-center" title={g.company_name ? `${g.ticker} — ${g.company_name} (Click to open Workspace Drawer)` : `${g.ticker} (Click to open Workspace Drawer)`}>
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation()
                                openTickerDrawer(g.ticker, g)
                              }}
                              className="inline-flex items-center gap-1 font-ticker text-[13px] text-text-primary tracking-ticker hover:text-green-custom transition-colors cursor-pointer"
                            >
                              <span>{g.ticker}</span>
                              <PanelRightOpen size={9} className="opacity-0 group-hover/ticker:opacity-80 text-info-custom" />
                            </button>
                            {g.company_name && (
                              <div className="pointer-events-none absolute bottom-full left-0 mb-1 hidden group-hover/ticker:flex bg-[#0d1218] border border-border-strong text-white text-[11px] font-mono px-2.5 py-1 shadow-2xl whitespace-nowrap z-50 rounded-none items-center gap-1.5 normal-case">
                                <span className="text-emerald-400 font-bold">{g.ticker}</span>
                                <span className="text-gray-500">·</span>
                                <span className="text-gray-200 font-medium">{g.company_name}</span>
                              </div>
                            )}
                          </div>
                          <div className="flex items-center gap-0.5 shrink-0 select-none">
                            {(g.dilution_risk_level === 'HIGH' || g.dilution_risk_level === 'MEDIUM' || g.is_pipe) && (
                              <span
                                className={`text-[8px] font-black px-1 py-[1px] shrink-0 border uppercase tracking-wider ${
                                  g.dilution_risk_level === 'HIGH'
                                    ? 'bg-red-600/25 text-[#ff003c] border-[#ff003c]/60'
                                    : 'bg-rose-950/50 text-rose-300 border-rose-500/40'
                                }`}
                                title={
                                  g.dilution_flags && g.dilution_flags.length > 0
                                    ? `SEC Dilution / PIPE Risk: ${g.dilution_flags.join(' | ')}`
                                    : 'Active SEC S-3 / 424B5 / PIPE dilution filing detected'
                                }
                              >
                                {g.dilution_label || 'DIL'}
                              </span>
                            )}
                            {lockedTicker === g.ticker && (
                              <span className="text-[8px] text-info-custom font-black shrink-0">
                                <Pin size={7} className="fill-current" />
                              </span>
                            )}
                            {rankChange > 0 && (
                              <span className="text-[9px] font-bold text-green-custom shrink-0" title={`Rank up by ${rankChange}`}>
                                ▲{rankChange}
                              </span>
                            )}
                            {rankChange < 0 && (
                              <span className="text-[9px] font-bold text-red-custom shrink-0" title={`Rank down by ${Math.abs(rankChange)}`}>
                                ▼{Math.abs(rankChange)}
                              </span>
                            )}
                            {g.is_repeat_runner && (
                              <span className="text-[9px] font-bold text-amber-custom bg-amber-custom/5 px-0.5 shrink-0" title="Recent Runner (24h)">
                                RR
                              </span>
                            )}
                            {g.is_follow_through && (
                              <span className="text-[9px] font-bold text-info-custom bg-info-custom/5 px-0.5 shrink-0" title="Fast Trade (24h)">
                                FT
                              </span>
                            )}
                          </div>
                        </div>
                      </td>

                      {/* 3. Price */}
                      <PriceCell last={g.last_price} prev={g.prev_close} />

                      {/* 4. Change (%) */}
                      <GapCell gap={g.gap_pct} />

                      {/* 5. Trend (simplified to minimal arrow/dash glyph) */}
                      {(() => {
                        const trend = getTrendIndicator(g.last_price, g.prev_close, g.open_price)
                        let glyph = '■'
                        let colorClass = 'text-text-muted'
                        if (trend.label === 'Strong Bullish') {
                          glyph = '▲'
                          colorClass = 'text-green-custom'
                        } else if (trend.label === 'Strong Bearish') {
                          glyph = '▼'
                          colorClass = 'text-red-custom'
                        }
                        return (
                          <td className="py-[3px] px-1.5 text-center select-none font-mono text-[11px] font-bold" title={trend.tooltip}>
                            <span className={colorClass}>{glyph}</span>
                          </td>
                        )
                      })()}

                      {/* 6. Float */}
                      <td className="py-[3px] px-1.5 text-right select-none font-mono text-[11px]">
                        <FloatCellInline float={g.float_shares} />
                      </td>

                      {/* 7, 8, 9. Conditional Columns based on scannerType */}
                      {scannerType === 'all_live' && (
                        <>
                          {/* Space to daily resistance */}
                          <td className="py-[3px] px-1.5 text-right select-none font-mono text-[11px]">
                            <div className="inline-flex items-center justify-end w-full group/tooltip relative">
                              {g.nearest_resistance_name === 'Blue Sky' ? (
                                <span className="text-info-custom font-bold">Blue Sky</span>
                              ) : g.nearest_resistance_dist != null ? (
                                <span className="text-text-secondary font-bold hover:text-text-primary transition-colors cursor-help">
                                  +{g.nearest_resistance_dist.toFixed(1)}%
                                </span>
                              ) : (
                                <span className="text-text-muted">—</span>
                              )}
                              {g.nearest_resistance_name !== 'Blue Sky' && g.nearest_resistance_name && (
                                <div className="pointer-events-none absolute bottom-full right-0 mb-1.5 hidden group-hover/tooltip:block bg-panel border border-border-subtle text-text-primary text-[10px] font-medium py-1 px-2 shadow-2xl w-48 leading-normal z-50 normal-case font-sans text-left">
                                  {g.nearest_resistance_name} @ ${g.nearest_resistance_val?.toFixed(2)}
                                  <span className="absolute top-full right-2 border-4 border-transparent border-t-panel" />
                                </div>
                              )}
                            </div>
                          </td>

                          {/* Sparkline */}
                          <td className="py-[3px] px-1.5 text-center select-none">
                            {((g.sparkline_1h && g.sparkline_1h.length > 1) || (g.sparkline_intraday && g.sparkline_intraday.length > 1) || (g.sparkline_5d && g.sparkline_5d.length > 1)) ? (
                              <Sparkline
                                points={
                                  (g.sparkline_1h && g.sparkline_1h.length > 1)
                                    ? g.sparkline_1h
                                    : ((g.sparkline_intraday && g.sparkline_intraday.length > 1) ? g.sparkline_intraday : g.sparkline_5d)
                                }
                                width={38}
                                height={10}
                                colorByLast5m={true}
                              />
                            ) : (
                              <span className="text-[10px] text-text-muted">—</span>
                            )}
                          </td>

                          {/* Catalyst Tag */}
                          <td className="py-[3px] px-1.5 text-left select-none font-mono text-[10px] font-bold">
                            <div className="inline-flex items-center group/tooltip relative">
                              {g.catalyst === 'Confirmed Catalyst' ? (
                                <span className="text-green-custom bg-green-custom/10 px-1 py-0.25 font-extrabold cursor-help">
                                  NEWS
                                </span>
                              ) : g.catalyst === 'Technical / No News' ? (
                                <span className="text-amber-custom bg-amber-custom/10 px-1 py-0.25 font-extrabold cursor-help" title="No news found, but high volume/momentum pump. Caution: prone to rug pull.">
                                  NO NEWS
                                </span>
                              ) : (
                                <span className="text-text-muted bg-text-muted/10 px-1 py-0.25 font-bold cursor-help" title="No news, low or unknown relative volume. Speculative pump.">
                                  SPEC
                                </span>
                              )}
                              {g.catalyst === 'Confirmed Catalyst' && g.news_headline && (
                                <div className="pointer-events-none absolute bottom-full left-0 mb-1.5 hidden group-hover/tooltip:block bg-panel border border-border-subtle text-text-primary text-[10px] font-medium py-1.5 px-2.5 shadow-2xl w-64 leading-normal z-50 normal-case font-sans text-left">
                                  {g.news_headline}
                                  <span className="absolute top-full left-2 border-4 border-transparent border-t-panel" />
                                </div>
                              )}
                            </div>
                          </td>
                        </>
                      )}

                      {scannerType === 'near_hod' && (
                        <>
                          {/* Pullback Count */}
                          <td className="py-[3px] px-1.5 text-center select-none font-mono text-[11px]">
                            {g.consec_red_1m != null ? (
                              <span className={g.consec_red_1m >= 2 ? 'text-amber-custom bg-amber-custom/10 px-1.5 py-0.25 font-extrabold animate-pulse' : 'text-text-muted'}>
                                {g.consec_red_1m}R
                              </span>
                            ) : (
                              <span className="text-text-muted">—</span>
                            )}
                          </td>

                          {/* Distance to 9 EMA */}
                          <td className="py-[3px] px-1.5 text-right select-none font-mono text-[11px]">
                            {g.ema9_dist_pct != null ? (
                              <span className={
                                Math.abs(g.ema9_dist_pct) <= 0.5
                                  ? 'text-green-custom bg-green-custom/10 px-1 py-0.25 font-bold'
                                  : g.ema9_dist_pct > 1.5
                                  ? 'text-red-custom bg-red-custom/10 px-1'
                                  : 'text-text-secondary'
                              }>
                                {g.ema9_dist_pct >= 0 ? '+' : ''}{g.ema9_dist_pct.toFixed(2)}%
                              </span>
                            ) : (
                              <span className="text-text-muted">—</span>
                            )}
                          </td>

                          {/* Psych distance */}
                          <td className="py-[3px] px-1.5 text-right select-none font-mono text-[11px] font-medium text-text-secondary">
                            {g.next_psych_level != null && g.psych_dist_cents != null ? (
                              <span>
                                ${g.next_psych_level.toFixed(2)} (<span className="text-info-custom font-bold">+{Math.round(g.psych_dist_cents)}c</span>)
                              </span>
                            ) : (
                              <span className="text-text-muted">—</span>
                            )}
                          </td>
                        </>
                      )}

                      {scannerType === 'high_rvol' && (
                        <>
                          {/* RVOL */}
                          <td className={`py-[3px] px-1.5 text-right select-none font-mono text-[11px] font-bold ${getRvolColor(g.rvol_15m)}`}>
                            {g.rvol_15m != null ? `${g.rvol_15m.toFixed(1)}x` : '—'}
                          </td>

                          {/* Vol Ratio */}
                          <td className="py-[3px] px-1.5 text-right select-none font-mono text-[11px]">
                            {g.volume_ratio != null ? (
                              <span className={g.volume_ratio >= 2.0 ? 'text-amber-custom font-bold' : 'text-text-secondary'}>
                                {g.volume_ratio.toFixed(1)}x
                              </span>
                            ) : (
                              <span className="text-text-muted/40">—</span>
                            )}
                          </td>

                          {/* Pattern / 10m RVOL */}
                          <td className="py-[3px] px-1.5 text-right select-none font-mono text-[11px] font-bold">
                            {g.active_patterns && g.active_patterns.length > 0 ? (
                              <span className="text-gainer bg-gainer/15 border border-gainer/30 px-1 py-0.25 text-[9px] uppercase font-bold tracking-wider">
                                {g.active_patterns[0].replace('_', ' ')}
                              </span>
                            ) : (g.rvol_10m ?? g.rvol_1m) != null ? (
                              <span className={(g.rvol_10m ?? g.rvol_1m)! >= 2.0 ? 'text-purple-400 bg-purple-400/10 px-1.5 py-0.25 animate-pulse' : 'text-text-secondary'}>
                                {(g.rvol_10m ?? g.rvol_1m)!.toFixed(1)}x
                              </span>
                            ) : (
                              <span className="text-text-muted/40">—</span>
                            )}
                          </td>
                        </>
                      )}
                    </tr>

                    {/* Expanded Detail HUD Drawer Row */}
                    <tr>
                      <td colSpan={colSpanCount} className="p-0 border-b border-border-subtle bg-[#0B0E14]">
                        <div
                          className={`grid transition-all duration-200 ease-in-out ${
                            isExpanded ? 'grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0'
                          }`}
                        >
                          <div className="overflow-hidden">
                            <div className="py-2.5 px-3.5 bg-[#0E1116] space-y-2 select-none">
                              {/* 1. Dynamic Alert Banner (Top Bar) */}
                              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle/60 pb-2">
                                <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px]">
                                  {playStatus && (
                                    <span className={`inline-flex items-center px-1.5 py-0.5 font-bold border border-current bg-transparent ${playStatus.className}`}>
                                      {playStatus.label}
                                    </span>
                                  )}
                                  {consolStatus && (
                                    <span className={`inline-flex items-center px-1.5 py-0.5 font-bold border border-current bg-transparent ${consolStatus.className}`}>
                                      {consolStatus.label}
                                    </span>
                                  )}
                                  {vwapStatus && (
                                    <span className={`inline-flex items-center px-1.5 py-0.5 font-bold border border-current bg-transparent ${vwapStatus.className}`}>
                                      {vwapStatus.label}
                                    </span>
                                  )}
                                  {hodStatus && (
                                    <span className={`inline-flex items-center px-1.5 py-0.5 font-bold border ${hodStatus.className}`}>
                                      {hodStatus.label}
                                    </span>
                                  )}
                                </div>
                                <div className="flex items-center gap-1.5 text-[11px] font-sans truncate shrink-0">
                                  <span className="text-[#808080]">Sector:</span>
                                  <span className={`font-semibold ${g.sector ? 'text-text-primary' : 'text-text-muted/40'}`}>
                                    {g.sector ?? '—'}
                                  </span>
                                </div>
                              </div>

                              {/* 2. 3-Column Grid Layout (CSS Grid) */}
                              <div className="grid grid-cols-[1.2fr_1.2fr_1fr] gap-3 text-xs leading-[1.2] items-stretch pt-0.5">
                                {/* Column 1 (Volume & Execution) */}
                                <div className="grid grid-cols-[auto_1fr] gap-x-2.5 gap-y-1.5 items-center self-start">
                                  <span className="text-[11px] text-[#808080] whitespace-nowrap select-none">Volume:</span>
                                  <div className="font-mono text-[12px]">
                                    {g.volume != null ? (
                                      <span className="text-text-primary font-bold">{fmtVol(g.volume)}</span>
                                    ) : (
                                      <span className="text-text-muted/40 font-bold">—</span>
                                    )}
                                  </div>

                                  <MetricLabelWithTooltip
                                    label="RVOL (15m):"
                                    tooltip="Relative Volume over the last 15 minutes compared to historical average. Higher values indicate unusual/strong activity."
                                  />
                                  <div className="font-mono text-[12px]">
                                    {g.rvol_15m != null ? (
                                      <span className={`inline-flex font-bold ${getRvolBadgeStyle(g.rvol_15m).className}`}>
                                        {getRvolBadgeStyle(g.rvol_15m).label}
                                      </span>
                                    ) : (
                                      <span className="text-text-muted/40 font-bold">—</span>
                                    )}
                                  </div>

                                  <MetricLabelWithTooltip
                                    label="Spread (Cents/%):"
                                    tooltip="Bid-ask spread in cents and percentage of last price. Lower spread (<1%) implies better liquidity."
                                  />
                                  <div className="font-mono text-[12px]">
                                    {spreadFormatted ? (
                                      <span className={`font-bold ${spreadPctStyle.className}`}>
                                        {spreadFormatted}
                                      </span>
                                    ) : (
                                      <span className="text-text-muted/40 font-bold">—</span>
                                    )}
                                  </div>

                                  <span className="text-[11px] text-[#808080] whitespace-nowrap select-none">Trade Time:</span>
                                  <div className="font-mono text-[12px]">
                                    {formattedTradeTime ? (
                                      <span className="text-text-primary font-bold">{formattedTradeTime}</span>
                                    ) : (
                                      <span className="text-text-muted/40 font-bold">—</span>
                                    )}
                                  </div>
                                </div>

                                {/* Column 2 (Structure & Volatility) */}
                                <div className="grid grid-cols-[auto_1fr] gap-x-2.5 gap-y-1.5 items-center self-start border-l border-border-subtle/30 pl-3">
                                  <MetricLabelWithTooltip
                                    label="ATR (1m):"
                                    tooltip="1-minute Average True Range. Use to check if a tight 20-cent stop fits this stock's volatility."
                                  />
                                  <div className="font-mono text-[12px]">
                                    {g.atr_14 != null ? (
                                      <span className="text-text-primary font-bold">${g.atr_14.toFixed(3)}</span>
                                    ) : (
                                      <span className="text-text-muted/40 font-bold">—</span>
                                    )}
                                  </div>

                                  <MetricLabelWithTooltip
                                    label="ATR/VWAP:"
                                    tooltip="Distance from Volume Weighted Average Price in ATR units. Near 0 indicates a reversion/consolidation test."
                                  />
                                  <div className="font-mono text-[12px]">
                                    {g.atr_vwap != null ? (
                                      <span className={`font-bold ${getAtrVwapStyle(g.atr_vwap).className}`}>
                                        {getAtrVwapStyle(g.atr_vwap).text}
                                      </span>
                                    ) : (
                                      <span className="text-text-muted/40 font-bold">—</span>
                                    )}
                                  </div>

                                  <MetricLabelWithTooltip
                                    label="ZenV (Slope):"
                                    tooltip="The 2-minute slope of volume acceleration. Positive (▲) values indicate escalating buyer urgency."
                                  />
                                  <div className="font-mono text-[12px]">
                                    {g.zen_v != null ? (
                                      <span className={`font-bold ${getZenVStyle(g.zen_v).className}`}>
                                        {getZenVStyle(g.zen_v).text}
                                      </span>
                                    ) : (
                                      <span className="text-text-muted/40 font-bold">—</span>
                                    )}
                                  </div>

                                  <MetricLabelWithTooltip
                                    label="Float:"
                                    tooltip="Total shares in floating supply. Lower float (<10M) enables higher volatility."
                                  />
                                  <div className="font-mono text-[12px]">
                                    <FloatCellInline float={g.float_shares} />
                                  </div>
                                </div>

                                {/* Column 3 (Visual & Actions) */}
                                <div className="flex flex-col justify-between h-full gap-2 pl-3 border-l border-border-subtle/30 self-stretch">
                                  <div className="space-y-1">
                                    <span className="text-[10px] font-bold text-[#808080] uppercase tracking-wider select-none block">
                                      Trend Sparkline
                                    </span>
                                    {sparklinePoints && sparklinePoints.length > 1 ? (
                                      <div className="bg-[#12161c] p-1 border border-border-subtle flex items-center justify-center w-full">
                                        <Sparkline
                                          points={sparklinePoints}
                                          width={140}
                                          height={28}
                                          colorByLast5m={true}
                                        />
                                      </div>
                                    ) : (
                                      <div className="bg-[#12161c] p-1.5 border border-border-subtle/30 text-[10px] text-text-muted/40 font-mono text-center">
                                        No Sparkline
                                      </div>
                                    )}
                                  </div>

                                  <div className="flex flex-col gap-1 select-none w-full">
                                    <button
                                      onClick={(e) => {
                                        e.stopPropagation()
                                        onOpenModal(g)
                                      }}
                                      className="w-full flex items-center justify-center gap-1 px-2 py-1 text-[11px] font-bold text-white bg-green-custom/80 hover:bg-green-custom transition-all"
                                    >
                                      <Maximize2 size={11} />
                                      Detailed View
                                    </button>
                                    <button
                                      onClick={(e) => {
                                        e.stopPropagation()
                                        handleResearch(g)
                                      }}
                                      className="w-full flex items-center justify-center gap-1 px-2 py-1 text-[11px] font-bold text-text-secondary hover:text-text-primary bg-[#12161c] hover:bg-[#1b222d] border border-border-subtle transition-all"
                                    >
                                      <ExternalLink size={11} />
                                      Research Ticker
                                    </button>
                                  </div>
                                </div>
                              </div>

                              {/* Headline Footer */}
                              <div className="mt-1 pt-1.5 border-t border-border-subtle/60 flex items-start gap-1.5 text-[11px]">
                                <span className="text-[#808080] font-bold uppercase select-none shrink-0 text-[10px]">Headline:</span>
                                {g.catalyst === 'Technical / No News' ? (
                                  <span className="inline-flex items-center gap-1 text-[10px] font-bold text-amber-custom">
                                    ⚠️ Speculative Volatility / No News
                                    <span className="text-text-muted font-normal">
                                      — High RVOL, no news catalyst in 24h
                                    </span>
                                  </span>
                                ) : g.catalyst === 'Speculative' ? (
                                  <span className="inline-flex items-center gap-1 text-[10px] font-semibold text-text-secondary">
                                    ? Unconfirmed Momentum
                                    <span className="text-text-muted font-normal">
                                      — Low RVOL, no news confirmed
                                    </span>
                                  </span>
                                ) : g.catalyst === 'Confirmed Catalyst' && g.news_headline ? (
                                  <span className="text-text-primary leading-normal block max-w-2xl font-medium text-[11px]">{g.news_headline}</span>
                                ) : (
                                  <span className="text-text-muted/40 italic text-[10px]">No recent news</span>
                                )}
                              </div>
                            </div>
                          </div>
                        </div>
                      </td>
                    </tr>
                  </Fragment>
                )
              })
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}

// ── Actionability badge helpers (kept here since they're table-specific) ───

function computePlayStatus(rvol: number | null | undefined, mom: number | null | undefined) {
  if (rvol == null || mom == null) return null
  if (rvol >= 2.0 && mom >= 1.0)   return { label: '🔥 Active In-Play', className: 'text-amber-custom animate-pulse' }
  if (rvol >= 1.5 || mom >= 0.5)   return { label: '⚡ Actionable',     className: 'text-amber-custom' }
  if (mom < -1.5)                  return { label: '❄️ Fading',         className: 'text-red-custom' }
  return { label: '💤 Drifting / Cold', className: 'text-text-muted' }
}

function computeHodStatus(last: number | null | undefined, high: number | null | undefined) {
  if (last == null || high == null || high <= 0) return null
  const pctOff = ((high - last) / high) * 100
  if (pctOff <= 0.2) return { label: '🎯 At HOD', className: 'text-emerald-400 bg-emerald-400/10 border-emerald-400/30 font-bold' }
  if (pctOff <= 1.5) return { label: `🎯 Near HOD (${pctOff.toFixed(1)}% off)`, className: 'text-emerald-400 bg-emerald-400/10 border-emerald-400/30 font-bold' }
  if (pctOff <= 5.0) return { label: `📈 Pullback (${pctOff.toFixed(1)}% off)`, className: 'text-amber-400 bg-amber-400/10 border-amber-400/30' }
  return { label: `⚠️ Off HOD (${pctOff.toFixed(1)}% off)`, className: 'text-red-400/80 bg-red-400/10 border-red-400/20' }
}

// Keep parameter name 'atrVwap' to preserve exact implementation logic
function computeVwapStatus(atrVwap: number | null | undefined) {
  if (atrVwap == null) return null
  const absAtr = Math.abs(atrVwap)
  if (absAtr <= 0.4) return { label: '⚡ Nearing VWAP Cross', className: 'text-green-custom font-bold animate-pulse' }
  if (atrVwap > 0)    return { label: `📈 Above VWAP (+${atrVwap.toFixed(1)} ATR)`, className: 'text-green-custom' }
  return { label: `📉 Below VWAP (${atrVwap.toFixed(1)} ATR)`, className: 'text-red-custom' }
}

function computeConsolStatus(zen: number | null | undefined, mom: number | null | undefined) {
  if (zen == null || mom == null) return null
  if (Math.abs(zen) <= 0.25 && Math.abs(mom) <= 0.5) return { label: '⏳ Consolidating',  className: 'text-info-custom' }
  if (zen > 0.25  && mom > 0.5)  return { label: '🚀 Breaking Out',   className: 'text-green-custom font-bold' }
  if (zen < -0.25 && mom < -0.5) return { label: '📉 Breaking Down',  className: 'text-red-custom' }
  return { label: '📊 Trending', className: 'text-text-secondary' }
}

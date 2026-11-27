'use client'

import React, { useState, useEffect, useMemo, useCallback } from 'react'
import Link from 'next/link'
import { MTFInPlayItem, MTFScannerData, MTFFilters, getMTFScanner } from '@/lib/api'
import { fmtFloat, fmtVol } from '@/lib/format'
import { useSharedWebSocket } from '@/components/live-gainers/useAlertStream'
import {
  Flame,
  Zap,
  SlidersHorizontal,
  RefreshCw,
  LayoutGrid,
  Table as TableIcon,
  Search,
  ArrowUpRight,
  Shield,
  Layers,
  Crosshair,
  Volume2,
  VolumeX,
  RotateCcw
} from 'lucide-react'

export interface MTFScannerWidgetProps {
  items?: MTFInPlayItem[]
  initialData?: MTFScannerData
  onSelectTicker?: (ticker: string) => void
}

type PresetType = 'warrior' | 'high_conviction' | 'coincident' | 'nano_float' | 'all' | 'custom'
type SortField = 'score' | 'rvol' | 'float' | 'gap_pct' | 'price' | 'sr_dist'
type SortDir = 'asc' | 'desc'
type ViewMode = 'table' | 'grid'

export const MTFScannerWidget: React.FC<MTFScannerWidgetProps> = ({
  items: propItems,
  initialData,
  onSelectTicker
}) => {
  // State
  const [dataItems, setDataItems] = useState<MTFInPlayItem[]>(
    propItems ?? initialData?.in_play ?? []
  )
  const [loading, setLoading] = useState(false)
  const [lastUpdated, setLastUpdated] = useState<string>(
    initialData?.timestamp ? new Date(initialData.timestamp).toLocaleTimeString() : 'Just now'
  )
  const [totalScanned, setTotalScanned] = useState<number>(
    initialData?.total_scanned ?? dataItems.length
  )

  // Preset & Filters State
  const [preset, setPreset] = useState<PresetType>('warrior')
  const [minPrice, setMinPrice] = useState<number>(1.0)
  const [maxPrice, setMaxPrice] = useState<number>(20.0)
  const [minRvol, setMinRvol] = useState<number>(5.0)
  const [maxFloatM, setMaxFloatM] = useState<number | null>(20.0) // in millions
  const [minScore, setMinScore] = useState<number>(50)
  const [coincidentOnly, setCoincidentOnly] = useState<boolean>(false)
  const [searchQuery, setSearchQuery] = useState<string>('')

  // Display & UI state
  const [viewMode, setViewMode] = useState<ViewMode>('table')
  const [filterDrawerOpen, setFilterDrawerOpen] = useState(false)
  const [sortBy, setSortBy] = useState<SortField>('score')
  const [sortDir, setSortDir] = useState<SortDir>('desc')
  const [audioAlerts, setAudioAlerts] = useState<boolean>(false)

  // Shared WebSocket connection
  const { connected: wsConnected, subscribe } = useSharedWebSocket()

  // Fetch updated MTF scanner data from backend
  const fetchScannerData = useCallback(async (forceRefresh = false) => {
    setLoading(true)
    try {
      const filters: MTFFilters = {
        min_price: minPrice,
        max_price: maxPrice,
        min_rvol: minRvol,
        max_float: maxFloatM !== null ? maxFloatM * 1_000_000 : undefined,
        min_score: minScore,
        coincident_only: coincidentOnly,
        sort_by: sortBy,
        force_refresh: forceRefresh,
      }
      const res = await getMTFScanner(filters)
      if (res && res.in_play) {
        setDataItems(res.in_play)
        setTotalScanned(res.total_scanned ?? res.in_play.length)
        setLastUpdated(new Date().toLocaleTimeString())
      }
    } catch (err) {
      console.error('Failed to fetch MTF scanner data:', err)
    } finally {
      setLoading(false)
    }
  }, [minPrice, maxPrice, minRvol, maxFloatM, minScore, coincidentOnly, sortBy])

  // Sync prop changes
  useEffect(() => {
    if (propItems && propItems.length > 0) {
      setDataItems(propItems)
    }
  }, [propItems])

  // WebSocket listener for live MTF scanner broadcasts
  useEffect(() => {
    const unsubscribe = subscribe((msg: Record<string, unknown>) => {
      if (msg && msg.type === 'MTF_SCANNER_UPDATE' && Array.isArray(msg.in_play)) {
        setDataItems(msg.in_play as MTFInPlayItem[])
        setLastUpdated(new Date().toLocaleTimeString())
      }
    })
    return () => {
      unsubscribe()
    }
  }, [subscribe])

  // Periodic fallback refresh (every 30s) ONLY when WebSocket is disconnected
  useEffect(() => {
    if (wsConnected) return
    const timer = setInterval(() => {
      fetchScannerData(false)
    }, 30000)
    return () => clearInterval(timer)
  }, [fetchScannerData, wsConnected])

  // Apply preset logic
  const handleSelectPreset = (newPreset: PresetType) => {
    setPreset(newPreset)
    if (newPreset === 'warrior') {
      setMinPrice(1.0)
      setMaxPrice(20.0)
      setMinRvol(5.0)
      setMaxFloatM(20.0)
      setMinScore(50)
      setCoincidentOnly(false)
    } else if (newPreset === 'high_conviction') {
      setMinPrice(1.0)
      setMaxPrice(50.0)
      setMinRvol(3.0)
      setMaxFloatM(null)
      setMinScore(75)
      setCoincidentOnly(false)
    } else if (newPreset === 'coincident') {
      setMinPrice(1.0)
      setMaxPrice(50.0)
      setMinRvol(3.0)
      setMaxFloatM(null)
      setMinScore(50)
      setCoincidentOnly(true)
    } else if (newPreset === 'nano_float') {
      setMinPrice(1.0)
      setMaxPrice(15.0)
      setMinRvol(5.0)
      setMaxFloatM(10.0)
      setMinScore(50)
      setCoincidentOnly(false)
    } else if (newPreset === 'all') {
      setMinPrice(0.5)
      setMaxPrice(200.0)
      setMinRvol(1.0)
      setMaxFloatM(null)
      setMinScore(40)
      setCoincidentOnly(false)
    }
  }

  // Filtered and sorted items on client
  const filteredItems = useMemo(() => {
    return dataItems
      .filter((item) => {
        if (item.price < minPrice || item.price > maxPrice) return false
        const effectiveRvol = item.rvol ?? item.rvol_1m ?? 1.0
        if (effectiveRvol < minRvol) return false
        if (maxFloatM !== null && item.float_shares != null) {
          if (item.float_shares > maxFloatM * 1_000_000) return false
        }
        if (item.score < minScore) return false
        if (coincidentOnly && !item.is_coincident) return false
        if (searchQuery.trim()) {
          const q = searchQuery.toLowerCase()
          const tickerMatch = item.ticker.toLowerCase().includes(q)
          const companyMatch = (item.company_name ?? '').toLowerCase().includes(q)
          const sectorMatch = (item.sector ?? '').toLowerCase().includes(q)
          if (!tickerMatch && !companyMatch && !sectorMatch) return false
        }
        return true
      })
      .sort((a, b) => {
        let diff = 0
        if (sortBy === 'score') {
          diff = (a.score ?? 0) - (b.score ?? 0)
        } else if (sortBy === 'rvol') {
          const rA = a.rvol ?? a.rvol_1m ?? 0
          const rB = b.rvol ?? b.rvol_1m ?? 0
          diff = rA - rB
        } else if (sortBy === 'float') {
          const fA = a.float_shares ?? 999999999
          const fB = b.float_shares ?? 999999999
          diff = fA - fB
        } else if (sortBy === 'gap_pct') {
          diff = (a.gap_pct ?? 0) - (b.gap_pct ?? 0)
        } else if (sortBy === 'price') {
          diff = a.price - b.price
        } else if (sortBy === 'sr_dist') {
          const dA = Math.abs(a.sr_dist_pct ?? 0)
          const dB = Math.abs(b.sr_dist_pct ?? 0)
          diff = dA - dB
        }
        return sortDir === 'desc' ? -diff : diff
      })
  }, [dataItems, minPrice, maxPrice, minRvol, maxFloatM, minScore, coincidentOnly, searchQuery, sortBy, sortDir])

  const handleSort = (field: SortField) => {
    if (sortBy === field) {
      setSortDir((d) => (d === 'asc' ? 'desc' : 'asc'))
    } else {
      setSortBy(field)
      setSortDir('desc')
    }
  }

  // Helper formatting for Breakout Status
  const getStatusBadge = (item: MTFInPlayItem) => {
    if (item.is_coincident) {
      return {
        label: 'COINCIDENT S/R',
        badgeClass: 'bg-purple-500/20 text-purple-300 border-purple-500/40',
        icon: '⚡'
      }
    }
    const status = item.breakout_status || 'IN_ZONE'
    if (status === 'BROKE_RESISTANCE') {
      return {
        label: 'HOD / RES BREAKOUT',
        badgeClass: 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40',
        icon: '🚀'
      }
    }
    if (status === 'TESTING_RESISTANCE') {
      return {
        label: 'TESTING RESISTANCE',
        badgeClass: 'bg-amber-500/20 text-amber-300 border-amber-500/40',
        icon: '🎯'
      }
    }
    if (status === 'APPROACHING_RESISTANCE') {
      return {
        label: 'NEAR RESISTANCE',
        badgeClass: 'bg-sky-500/20 text-sky-300 border-sky-500/40',
        icon: '📈'
      }
    }
    if (status === 'BOUNCING_SUPPORT') {
      return {
        label: 'SUPPORT BOUNCE',
        badgeClass: 'bg-cyan-500/20 text-cyan-300 border-cyan-500/40',
        icon: '🛡️'
      }
    }
    if (status === 'TESTING_SUPPORT') {
      return {
        label: 'TESTING SUPPORT',
        badgeClass: 'bg-rose-500/20 text-rose-300 border-rose-500/40',
        icon: '⚠️'
      }
    }
    return {
      label: 'IN S/R ZONE',
      badgeClass: 'bg-slate-800 text-slate-300 border-slate-700',
      icon: '📊'
    }
  }

  const getScoreBadge = (score: number) => {
    if (score >= 75) {
      return 'bg-rose-500/20 text-rose-300 border-rose-500/50 shadow-[0_0_8px_rgba(244,63,94,0.2)]'
    }
    if (score >= 60) {
      return 'bg-amber-500/20 text-amber-300 border-amber-500/40'
    }
    return 'bg-slate-800 text-slate-300 border-slate-700'
  }

  return (
    <div className="bg-[#0b0f19] border border-slate-800 rounded-xl overflow-hidden shadow-2xl transition-all">
      {/* ── Single-Row Unified Control Bar ────────────────────────────────────────── */}
      <div className="bg-gradient-to-r from-slate-900 via-[#101726] to-slate-900 px-3.5 py-2.5 border-b border-slate-800 flex flex-wrap items-center justify-between gap-2.5">
        {/* Left: Title & Status */}
        <div className="flex items-center space-x-2.5">
          <div className="relative flex items-center justify-center">
            <span className={`w-2.5 h-2.5 rounded-full ${wsConnected ? 'bg-emerald-400' : 'bg-amber-400'} animate-pulse`} />
            <span className={`absolute w-4 h-4 rounded-full ${wsConnected ? 'bg-emerald-400/30' : 'bg-amber-400/30'} animate-ping`} />
          </div>
          <h3 className="text-sm font-black text-slate-100 tracking-tight flex items-center gap-1.5 font-sans">
            <Layers className="w-4 h-4 text-sky-400" />
            MTF S/R Level Matrix
          </h3>
          <span className="text-[11px] font-mono px-2 py-0.5 rounded-full bg-sky-500/15 text-sky-300 border border-sky-500/30 font-bold">
            {filteredItems.length} In-Play <span className="text-slate-500 font-normal text-[10px]">({totalScanned} Scanned)</span>
          </span>
        </div>

        {/* Center: Preset Tabs */}
        <div className="flex items-center space-x-1 overflow-x-auto py-0.5">
          <button
            onClick={() => handleSelectPreset('warrior')}
            className={`px-2.5 py-1 rounded-md text-xs font-semibold border flex items-center gap-1 transition-all ${
              preset === 'warrior'
                ? 'bg-amber-500/20 text-amber-300 border-amber-500/50 shadow-sm'
                : 'bg-slate-800/60 text-slate-400 border-slate-700/60 hover:text-slate-200'
            }`}
          >
            <Flame className="w-3 h-3 text-amber-400" />
            <span>Warrior Low-Float</span>
          </button>

          <button
            onClick={() => handleSelectPreset('high_conviction')}
            className={`px-2.5 py-1 rounded-md text-xs font-semibold border flex items-center gap-1 transition-all ${
              preset === 'high_conviction'
                ? 'bg-rose-500/20 text-rose-300 border-rose-500/50 shadow-sm'
                : 'bg-slate-800/60 text-slate-400 border-slate-700/60 hover:text-slate-200'
            }`}
          >
            <Zap className="w-3 h-3 text-rose-400" />
            <span>High Conviction (≥75)</span>
          </button>

          <button
            onClick={() => handleSelectPreset('coincident')}
            className={`px-2.5 py-1 rounded-md text-xs font-semibold border flex items-center gap-1 transition-all ${
              preset === 'coincident'
                ? 'bg-purple-500/20 text-purple-300 border-purple-500/50 shadow-sm'
                : 'bg-slate-800/60 text-slate-400 border-slate-700/60 hover:text-slate-200'
            }`}
          >
            <Shield className="w-3 h-3 text-purple-400" />
            <span>Coincident S/R</span>
          </button>

          <button
            onClick={() => handleSelectPreset('all')}
            className={`px-2 py-1 rounded-md text-xs font-semibold border transition-all ${
              preset === 'all'
                ? 'bg-slate-700 text-slate-100 border-slate-600 shadow-sm'
                : 'bg-slate-800/60 text-slate-400 border-slate-700/60 hover:text-slate-200'
            }`}
          >
            All (≥50)
          </button>
        </div>

        {/* Right: Search, Filter Drawer, View Mode, Refresh */}
        <div className="flex items-center space-x-2">
          {/* Quick Search */}
          <div className="relative w-32 md:w-40">
            <Search className="w-3 h-3 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              placeholder="Filter ticker..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              className="w-full pl-7 pr-2 py-1 bg-slate-900 text-xs text-slate-200 border border-slate-700 rounded-md placeholder-slate-500 focus:outline-none focus:border-sky-500 font-mono"
            />
          </div>

          <button
            onClick={() => setFilterDrawerOpen((v) => !v)}
            className={`p-1.5 rounded-lg text-xs font-semibold border transition-all ${
              filterDrawerOpen
                ? 'bg-sky-500/20 text-sky-300 border-sky-500/40'
                : 'bg-slate-800/80 text-slate-300 border-slate-700 hover:bg-slate-700'
            }`}
            title="Adjust Filter Thresholds"
          >
            <SlidersHorizontal className="w-3.5 h-3.5" />
          </button>

          <div className="flex items-center bg-slate-800 rounded-lg p-0.5 border border-slate-700">
            <button
              onClick={() => setViewMode('table')}
              className={`p-1 rounded text-xs transition-colors ${
                viewMode === 'table' ? 'bg-sky-600 text-white shadow' : 'text-slate-400 hover:text-slate-200'
              }`}
              title="Matrix Table View"
            >
              <TableIcon className="w-3.5 h-3.5" />
            </button>
            <button
              onClick={() => setViewMode('grid')}
              className={`p-1 rounded text-xs transition-colors ${
                viewMode === 'grid' ? 'bg-sky-600 text-white shadow' : 'text-slate-400 hover:text-slate-200'
              }`}
              title="Matrix Cards View"
            >
              <LayoutGrid className="w-3.5 h-3.5" />
            </button>
          </div>

          <button
            onClick={() => setAudioAlerts((v) => !v)}
            className={`p-1.5 rounded-lg text-xs border transition-colors ${
              audioAlerts
                ? 'bg-purple-500/20 text-purple-300 border-purple-500/40'
                : 'bg-slate-800/80 text-slate-400 border-slate-700 hover:text-slate-200'
            }`}
            title={audioAlerts ? 'Audio Alerts Enabled' : 'Audio Alerts Disabled'}
          >
            {audioAlerts ? <Volume2 className="w-3.5 h-3.5 text-purple-400" /> : <VolumeX className="w-3.5 h-3.5" />}
          </button>

          <button
            onClick={() => fetchScannerData(true)}
            disabled={loading}
            className="p-1.5 rounded-lg text-xs bg-slate-800 text-slate-300 border border-slate-700 hover:bg-slate-700 transition-all disabled:opacity-50"
            title={`Refresh scan (Synced ${lastUpdated})`}
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin text-sky-400' : ''}`} />
          </button>
        </div>
      </div>

      {/* ── Collapsible Filter Drawer ────────────────────────────────────────── */}
      {filterDrawerOpen && (
        <div className="bg-[#0d121f] px-4 py-3 border-b border-slate-800 grid grid-cols-2 md:grid-cols-5 gap-3 text-xs text-slate-300">
          <div>
            <label className="block text-[10px] font-bold text-slate-400 uppercase tracking-wider mb-1">
              Price Range ($)
            </label>
            <div className="flex items-center space-x-1.5 font-mono">
              <input
                type="number"
                step="0.5"
                min="0.1"
                value={minPrice}
                onChange={(e) => {
                  setMinPrice(parseFloat(e.target.value) || 0)
                  setPreset('custom')
                }}
                className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1 text-slate-200 text-xs"
              />
              <span className="text-slate-500">–</span>
              <input
                type="number"
                step="1"
                min="1"
                value={maxPrice}
                onChange={(e) => {
                  setMaxPrice(parseFloat(e.target.value) || 100)
                  setPreset('custom')
                }}
                className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1 text-slate-200 text-xs"
              />
            </div>
          </div>

          <div>
            <label className="block text-[10px] font-bold text-slate-400 uppercase tracking-wider mb-1">
              Min Relative Vol (RVOL)
            </label>
            <select
              value={minRvol}
              onChange={(e) => {
                setMinRvol(parseFloat(e.target.value))
                setPreset('custom')
              }}
              className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1 text-slate-200 text-xs font-mono"
            >
              <option value="1">≥ 1.0x</option>
              <option value="3">≥ 3.0x</option>
              <option value="5">≥ 5.0x (Warrior)</option>
              <option value="8">≥ 8.0x</option>
            </select>
          </div>

          <div>
            <label className="block text-[10px] font-bold text-slate-400 uppercase tracking-wider mb-1">
              Max Float Shares
            </label>
            <select
              value={maxFloatM === null ? 'any' : maxFloatM}
              onChange={(e) => {
                setMaxFloatM(e.target.value === 'any' ? null : parseFloat(e.target.value))
                setPreset('custom')
              }}
              className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1 text-slate-200 text-xs font-mono"
            >
              <option value="10">Under 10M (Nano)</option>
              <option value="20">Under 20M (Warrior)</option>
              <option value="50">Under 50M (Low Float)</option>
              <option value="any">Any Float</option>
            </select>
          </div>

          <div>
            <label className="block text-[10px] font-bold text-slate-400 uppercase tracking-wider mb-1">
              Min Confluence Score
            </label>
            <select
              value={minScore}
              onChange={(e) => {
                setMinScore(parseInt(e.target.value))
                setPreset('custom')
              }}
              className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1 text-slate-200 text-xs font-mono"
            >
              <option value="40">≥ 40 pts (Approaching)</option>
              <option value="50">≥ 50 pts (In-Play)</option>
              <option value="75">≥ 75 pts (High Conviction)</option>
            </select>
          </div>

          <div className="flex items-end">
            <button
              onClick={() => handleSelectPreset('warrior')}
              className="flex items-center justify-center space-x-1 w-full py-1.5 px-2 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs font-semibold border border-slate-700 transition-colors"
            >
              <RotateCcw className="w-3 h-3 text-slate-400" />
              <span>Reset Defaults</span>
            </button>
          </div>
        </div>
      )}

      {/* ── Content: Empty State or Level Matrix Table / Grid ─────────────────── */}
      {filteredItems.length === 0 ? (
        <div className="p-8 text-center space-y-2.5">
          <Crosshair className="w-6 h-6 text-slate-500 mx-auto" />
          <h4 className="text-xs font-bold text-slate-300">No stocks matching active MTF S/R filters</h4>
          <p className="text-[11px] text-slate-500 max-w-sm mx-auto font-mono">
            Priced ${minPrice}–${maxPrice} · RVOL ≥ {minRvol}x · Confluence ≥ {minScore} pts.
          </p>
          <button
            onClick={() => handleSelectPreset('all')}
            className="px-3 py-1 rounded bg-sky-600 hover:bg-sky-500 text-white text-xs font-semibold shadow transition-all mt-1"
          >
            Show All In-Play Stocks
          </button>
        </div>
      ) : viewMode === 'table' ? (
        /* ── Level Matrix Dense Execution Table ───────────────────────────── */
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs border-collapse font-mono">
            <thead>
              <tr className="bg-slate-900/90 text-[10px] text-slate-400 uppercase tracking-wider border-b border-slate-800 font-sans font-bold select-none">
                <th className="py-2.5 px-3">Symbol</th>
                <th className="py-2.5 px-3 cursor-pointer hover:text-slate-200" onClick={() => handleSort('price')}>
                  Price / Gap {sortBy === 'price' && (sortDir === 'desc' ? '↓' : '↑')}
                </th>
                <th className="py-2.5 px-3 cursor-pointer hover:text-slate-200" onClick={() => handleSort('sr_dist')}>
                  Active S/R Trigger {sortBy === 'sr_dist' && (sortDir === 'desc' ? '↓' : '↑')}
                </th>
                <th className="py-2.5 px-3">Immediate S/R Levels</th>
                <th className="py-2.5 px-3 cursor-pointer hover:text-slate-200" onClick={() => handleSort('score')}>
                  Score {sortBy === 'score' && (sortDir === 'desc' ? '↓' : '↑')}
                </th>
                <th className="py-2.5 px-3 cursor-pointer hover:text-slate-200" onClick={() => handleSort('rvol')}>
                  RVOL / Vol {sortBy === 'rvol' && (sortDir === 'desc' ? '↓' : '↑')}
                </th>
                <th className="py-2.5 px-3 cursor-pointer hover:text-slate-200" onClick={() => handleSort('float')}>
                  Float {sortBy === 'float' && (sortDir === 'desc' ? '↓' : '↑')}
                </th>
                <th className="py-2.5 px-3">Active Signals</th>
                <th className="py-2.5 px-3 text-right">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {filteredItems.map((item) => {
                const status = getStatusBadge(item)
                const effectiveRvol = item.rvol ?? item.rvol_1m ?? 1.0
                const isPositiveGap = (item.gap_pct ?? 0) >= 0
                const isHighConviction = item.score >= 75
                const isCoincident = item.is_coincident
                const distPct = item.sr_dist_pct ?? 0

                // Derived support & resistance display
                const nearestLevel = item.sr_price ? `$${item.sr_price.toFixed(2)}` : '—'
                const vwapVal = item.vwap ? `$${item.vwap.toFixed(2)}` : '—'

                return (
                  <tr
                    key={item.ticker}
                    onClick={() => onSelectTicker?.(item.ticker)}
                    className={`cursor-pointer transition-colors ${
                      isHighConviction
                        ? 'bg-rose-950/15 hover:bg-rose-900/25'
                        : isCoincident
                        ? 'bg-purple-950/15 hover:bg-purple-900/25'
                        : 'hover:bg-slate-800/40'
                    }`}
                  >
                    {/* Symbol & Name */}
                    <td className="py-2.5 px-3">
                      <div className="flex items-center space-x-1.5">
                        <span className="font-bold text-slate-100 text-sm hover:text-sky-300 font-mono">
                          {item.ticker}
                        </span>
                        {isCoincident && (
                          <span
                            title="Coincident Level: 5-min aligns with Daily S/R"
                            className="text-[10px] font-bold text-purple-400"
                          >
                            ⚡
                          </span>
                        )}
                      </div>
                      <div className="text-[10px] text-slate-400 font-sans truncate max-w-[110px]">
                        {item.company_name || item.sector || 'Equities'}
                      </div>
                    </td>

                    {/* Price & Gap % */}
                    <td className="py-2.5 px-3">
                      <div className="font-bold text-slate-200 font-mono text-xs">
                        ${item.price.toFixed(2)}
                      </div>
                      {item.gap_pct !== undefined && (
                        <span className={`text-[10px] font-bold font-mono ${isPositiveGap ? 'text-emerald-400' : 'text-rose-400'}`}>
                          {isPositiveGap ? '+' : ''}{item.gap_pct.toFixed(1)}%
                        </span>
                      )}
                    </td>

                    {/* S/R Trigger & Distance */}
                    <td className="py-2.5 px-3">
                      <div className="flex items-center space-x-1.5">
                        <span className={`px-1.5 py-0.5 rounded text-[10px] font-bold border font-sans ${status.badgeClass}`}>
                          {status.icon} {status.label}
                        </span>
                      </div>
                      <div className="text-[11px] text-slate-300 font-mono mt-0.5 flex items-center gap-1.5">
                        <span>Level: <strong className="text-slate-100">{nearestLevel}</strong></span>
                        <span className={`text-[10px] font-bold ${distPct >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                          ({distPct > 0 ? '+' : ''}{distPct.toFixed(1)}%)
                        </span>
                      </div>
                    </td>

                    {/* Immediate Support / Resistance & VWAP */}
                    <td className="py-2.5 px-3">
                      <div className="text-[11px] text-slate-300 font-mono space-y-0.5">
                        <div className="flex items-center gap-1.5">
                          <span className="text-[10px] text-slate-500 font-sans font-bold">TARGET:</span>
                          <span className="font-bold text-sky-300">{nearestLevel}</span>
                          <span className="text-[9px] text-slate-400">({item.sr_type})</span>
                        </div>
                        <div className="flex items-center gap-1.5 text-[10px] text-slate-400">
                          <span className="text-[9px] text-slate-500 font-sans font-bold">VWAP:</span>
                          <span>{vwapVal}</span>
                        </div>
                      </div>
                    </td>

                    {/* Confluence Score */}
                    <td className="py-2.5 px-3">
                      <span className={`px-2 py-0.5 rounded font-black border text-xs font-mono inline-block ${getScoreBadge(item.score)}`}>
                        {item.score} <span className="text-[9px] font-normal opacity-80">pts</span>
                      </span>
                    </td>

                    {/* RVOL & Volume */}
                    <td className="py-2.5 px-3">
                      <div className="flex items-center gap-1">
                        {effectiveRvol >= 5.0 && <Flame className="w-3 h-3 text-amber-400" />}
                        <span className={`font-bold font-mono text-xs ${effectiveRvol >= 5.0 ? 'text-amber-300' : 'text-slate-300'}`}>
                          {effectiveRvol.toFixed(1)}x
                        </span>
                      </div>
                      <div className="text-[10px] text-slate-500 font-mono">
                        {fmtVol(item.volume)}
                      </div>
                    </td>

                    {/* Float */}
                    <td className="py-2.5 px-3">
                      <span className={`font-bold font-mono text-xs ${
                        item.float_shares && item.float_shares < 10_000_000
                          ? 'text-purple-300'
                          : item.float_shares && item.float_shares <= 20_000_000
                          ? 'text-sky-300'
                          : 'text-slate-300'
                      }`}>
                        {fmtFloat(item.float_shares)}
                      </span>
                    </td>

                    {/* Signals Micro-Chips */}
                    <td className="py-2.5 px-3">
                      <div className="flex flex-wrap gap-1 max-w-[200px]">
                        {item.signals.slice(0, 3).map((s) => (
                          <span
                            key={s}
                            className="text-[9px] px-1 py-0.2 rounded bg-slate-800/90 text-slate-300 border border-slate-700/60 font-mono"
                          >
                            {s.replace(/_/g, ' ')}
                          </span>
                        ))}
                        {item.signals.length > 3 && (
                          <span className="text-[9px] text-slate-500 font-mono">
                            +{item.signals.length - 3}
                          </span>
                        )}
                      </div>
                    </td>

                    {/* Action */}
                    <td className="py-2.5 px-3 text-right">
                      <Link
                        href={`/alerts?symbol=${item.ticker}`}
                        className="inline-flex items-center space-x-1 px-2 py-1 rounded bg-sky-600/20 hover:bg-sky-600/40 text-sky-300 text-xs font-semibold border border-sky-500/30 transition-colors"
                      >
                        <span>Alerts</span>
                        <ArrowUpRight className="w-3 h-3" />
                      </Link>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      ) : (
        /* ── Compact Cards Matrix View ────────────────────────────────────── */
        <div className="p-3 grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2.5">
          {filteredItems.map((item) => {
            const status = getStatusBadge(item)
            const isHighConviction = item.score >= 75
            const isCoincident = item.is_coincident
            const effectiveRvol = item.rvol ?? item.rvol_1m ?? 1.0
            const isPositiveGap = (item.gap_pct ?? 0) >= 0

            return (
              <div
                key={item.ticker}
                onClick={() => onSelectTicker?.(item.ticker)}
                className={`p-3 rounded-lg border cursor-pointer transition-all hover:-translate-y-0.5 hover:shadow-lg ${
                  isHighConviction
                    ? 'bg-rose-950/20 border-rose-700/50 hover:border-rose-500'
                    : isCoincident
                    ? 'bg-purple-950/20 border-purple-700/50 hover:border-purple-500'
                    : 'bg-slate-900/80 border-slate-800 hover:border-sky-500/60'
                }`}
              >
                <div className="flex items-start justify-between">
                  <div>
                    <div className="flex items-center space-x-2">
                      <span className="font-mono font-black text-slate-100 text-sm">{item.ticker}</span>
                      <span className="text-xs font-mono text-slate-300">${item.price.toFixed(2)}</span>
                      {item.gap_pct !== undefined && (
                        <span className={`text-[10px] font-mono font-bold ${isPositiveGap ? 'text-emerald-400' : 'text-rose-400'}`}>
                          {isPositiveGap ? '+' : ''}{item.gap_pct.toFixed(1)}%
                        </span>
                      )}
                    </div>
                    <span className={`inline-block mt-1 px-1.5 py-0.2 rounded text-[9px] font-bold border font-sans ${status.badgeClass}`}>
                      {status.icon} {status.label}
                    </span>
                  </div>

                  <span className={`px-2 py-0.5 rounded font-black border text-xs font-mono ${getScoreBadge(item.score)}`}>
                    {item.score} pts
                  </span>
                </div>

                <div className="mt-2.5 pt-2 border-t border-slate-800/80 flex items-center justify-between text-xs font-mono text-slate-400">
                  <div>
                    <span className="text-[10px] text-slate-500 font-sans">LEVEL: </span>
                    <strong className="text-slate-200">${(item.sr_price ?? item.price).toFixed(2)}</strong>
                    <span className="text-[10px] text-slate-500 ml-1">({item.sr_type})</span>
                  </div>
                  <div>
                    <span className="text-[10px] text-slate-500 font-sans">RVOL: </span>
                    <strong className={effectiveRvol >= 5.0 ? 'text-amber-400' : 'text-slate-300'}>
                      {effectiveRvol.toFixed(1)}x
                    </strong>
                  </div>
                  <div>
                    <span className="text-[10px] text-slate-500 font-sans">FLOAT: </span>
                    <strong className="text-sky-300">{fmtFloat(item.float_shares)}</strong>
                  </div>
                </div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}


import api, { BASE } from './client'
import {
  Gainer,
  LatestGainersSummary,
  LiveGainerSnapshot,
  TickerHistoryItem,
  TickerAppearance,
  RepeatRunner,
  FloatBucket,
  FollowThroughResult,
  SectorRotationItem,
  PipeScanResult,
} from './types'

export const getGainers = (params?: {
  date?: string
  min_gap?: number
  max_float?: number
  min_rvol?: number
  sector?: string
}) => api.get<Gainer[]>('/api/gainers', { params }).then(r => r.data)

export const getGainersSummary = () =>
  api.get<LatestGainersSummary>('/api/gainers/summary').then(r => r.data)

export const getGainersByDate = (date: string) =>
  api.get<Gainer[]>('/api/gainers', { params: { date } }).then(r => r.data)

export const getLiveGainers = (force = false) =>
  api.get<LiveGainerSnapshot>('/api/gainers/live', {
    params: force ? { force: 1 } : undefined
  }).then(r => r.data)

export const getLivePrices = (tickers: string[]) =>
  api.get<{ prices: Record<string, number | null> }>('/api/chart/live-price', {
    params: { tickers: tickers.join(',') },
  }).then(r => r.data.prices)

export const getTickerHistory = (params?: {
  period?: 'week' | 'month' | 'year' | 'all'
  search?: string
  sort?: 'appearances' | 'last_seen' | 'avg_gap' | 'first_seen'
  limit?: number
  date?: string
  min_gap?: number
  max_float?: number
  min_rvol?: number
  sector?: string
  min_price?: number
  max_price?: number
}) => api.get<TickerHistoryItem[]>('/api/gainers/ticker-history', { params }).then(r => r.data)

export const getTickerAppearances = (ticker: string, period?: string) =>
  api.get<TickerAppearance[]>(`/api/gainers/ticker/${ticker}`, {
    params: period ? { period } : undefined
  }).then(r => r.data)

export const getHeatmap = (params?: {
  period?: string
  view?: string
  date?: string
  min_gap?: number
  max_float?: number
  min_rvol?: number
  sector?: string
}) => api.get('/api/gainers/heatmap', { params }).then(r => r.data)

export const getGainersExportUrl = (params?: Record<string, string | number>) => {
  const q = new URLSearchParams(
    Object.entries(params ?? {}).map(([k, v]) => [k, String(v)])
  ).toString()
  return `${BASE}/api/gainers/export${q ? '?' + q : ''}`
}

export const getSectors = () =>
  api.get<string[]>('/api/gainers/sectors').then(r => r.data)

export const getRepeatRunners = () =>
  api.get<RepeatRunner[]>('/api/gainers/repeat-runners').then(r => r.data)

export const getFloatBuckets = (date?: string) =>
  api.get<{ date: string; buckets: FloatBucket[] }>('/api/gainers/float-buckets', {
    params: date ? { date } : undefined
  }).then(r => r.data)

export const getFollowThrough = () =>
  api.get<{ date: string; results: FollowThroughResult[] }>('/api/gainers/follow-through').then(r => r.data)

export const getSectorRotation = () =>
  api.get<SectorRotationItem[]>('/api/gainers/sector-rotation').then(r => r.data)

export const getPipeScan = (date: string) =>
  api.get<PipeScanResult[]>('/api/gainers/pipe-scan', { params: { date } }).then(r => r.data)

export interface EdgeMatrixStats {
  samples: number
  win_rate_pct: number | null
  avg_mfe_15m_pct: number | null
  avg_mae_15m_pct: number | null
  d1_continuation_rate_pct: number | null
  avg_gap_pct: number | null
}

export interface EdgeMatrixFloatCatalystRow extends EdgeMatrixStats {
  float_category: string
  catalyst_tier: string
}

export interface EdgeMatrixRvolRow extends EdgeMatrixStats {
  rvol_bucket: string
}

export interface EdgeMatrixTodRow extends EdgeMatrixStats {
  time_of_day: string
}

export interface EdgeMatrixReflection {
  date: string
  reflection_text: string
  lessons_json?: {
    avoid_sectors?: string[]
    max_float?: number
    key_takeaways?: string[]
  }
}

export interface EdgeMatrixData {
  days: number
  total_samples: number
  generated_at: string
  by_float_catalyst: EdgeMatrixFloatCatalystRow[]
  by_rvol: EdgeMatrixRvolRow[]
  by_time_of_day: EdgeMatrixTodRow[]
  top_edges: EdgeMatrixFloatCatalystRow[]
  recent_reflections: EdgeMatrixReflection[]
}

export interface DilutionBadge {
  ticker: string
  has_dilution_risk: boolean
  severity: 'HIGH' | 'MEDIUM' | 'NONE'
  label: string
  flags: string[]
  forms: string[]
  is_pipe: boolean
  deal_score: number | null
  filing_date: string | null
  filing_url: string | null
}

export const getEdgeMatrix = (days = 90, force = false) =>
  api.get<EdgeMatrixData>('/api/gainers/edge-matrix', { params: { days, force } }).then(r => r.data)

export const getDilutionBadges = (tickers: string[]) =>
  api.get<{ badges: Record<string, DilutionBadge> }>('/api/gainers/dilution-badges', {
    params: { tickers: tickers.join(',') },
  }).then(r => r.data.badges)

export const triggerDilutionScan = (limit = 20, force = false) =>
  api.post<{ date: string; scanned: number; flagged: number; badges: Record<string, DilutionBadge> }>(
    '/api/gainers/dilution-scan',
    null,
    { params: { limit, force } },
  ).then(r => r.data)

import api, { API_TOKEN, BASE } from './client'
import { ChartCapture, LLMJob, CachedReport } from './types'

interface JobResponse { job_id: string; status: string; cached?: false }
interface CacheResponse { cached: true; report: string; version: number; created_at: string }
type ResearchResponse = JobResponse | CacheResponse

export const getCharts = (params?: {
  ticker?: string
  setup_type?: string
  tag?: string
  date_from?: string
  date_to?: string
  min_cleanliness?: number
}) => api.get<ChartCapture[]>('/api/charts', { params }).then(r => r.data)

export const getChart = (id: number) =>
  api.get<ChartCapture>(`/api/charts/${id}`).then(r => r.data)

export interface ChartDataPayload {
  ohlcv: Array<{ time: number; open: number; high: number; low: number; close: number }>
  volume: Array<{ time: number; value: number }>
  ema_9?: Array<{ time: number; value: number }>
  ema_20?: Array<{ time: number; value: number }>
  ema_21?: Array<{ time: number; value: number }>
  ema_50?: Array<{ time: number; value: number }>
  ema_55?: Array<{ time: number; value: number }>
  ema_100?: Array<{ time: number; value: number }>
  vwap?: Array<{ time: number; value: number }>
}

export const getChartData = (ticker: string, date: string, mini = true) =>
  api
    .get<ChartDataPayload>('/api/research/chart-data', { params: { ticker, date, mini } })
    .then(r => r.data)

export const uploadChart = (formData: FormData) =>
  api.post<{ id: number; image_path: string }>('/api/charts', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  }).then(r => r.data)

export const updateChart = (
  id: number,
  data: Partial<Pick<ChartCapture, 'notes' | 'cleanliness_score' | 'setup_type' | 'timeframe'> & { tags: string[] }>
) => api.put(`/api/charts/${id}`, data).then(r => r.data)

export const deleteChart = (id: number) =>
  api.delete(`/api/charts/${id}`).then(r => r.data)

export const importGeminiAnalysis = (
  chartId: number,
  analysisText: string,
  annotatedImage?: File
) => {
  if (annotatedImage) {
    const fd = new FormData()
    fd.append('analysis_text', analysisText)
    fd.append('annotated_image', annotatedImage)
    return api.post(`/api/charts/${chartId}/gemini-import`, fd, {
      headers: { 'Content-Type': 'multipart/form-data' },
    }).then(r => r.data)
  }
  return api.post(`/api/charts/${chartId}/gemini-import`, { analysis_text: analysisText }).then(r => r.data)
}

export const startResearch = (ticker: string, date?: string, force = false) =>
  api.post<ResearchResponse>('/api/research', { ticker, date, force }).then(r => r.data)

export const startRiskDetection = (ticker: string, force = false) =>
  api.post<ResearchResponse>('/api/research/risk', { ticker, force }).then(r => r.data)

export const startCatalystAnalysis = (ticker: string, date?: string, force = false) =>
  api.post<ResearchResponse>('/api/research/catalyst', { ticker, date, force }).then(r => r.data)

export const startDeepContext = (ticker: string, force = false) =>
  api.post<ResearchResponse>('/api/research/context', { ticker, force }).then(r => r.data)

export const startPipeAnalysis = (ticker: string, date?: string) =>
  api.post<JobResponse>('/api/research/pipe', { ticker, date }).then(r => r.data)

export interface TradePlanKeyLevels {
  entry_trigger: string
  stop_loss: string
  invalidation_level: string
  targets: string[]
  support_levels: string[]
  resistance_levels: string[]
  vwap_context: string
}

export interface TradePlanData {
  ticker: string
  verdict: 'GO' | 'NO_GO' | 'WATCH'
  setup_grade: 'A' | 'B' | 'C' | 'D' | 'F'
  conviction_score: number
  catalyst_tier: string
  catalyst_summary: string
  dilution_pipe_risk_score: number
  dilution_pipe_flags: string[]
  key_levels: TradePlanKeyLevels
  bull_case: string[]
  bear_invalidation: string[]
  chart_vision_notes: string
  execution_plan: string
}

export interface TradePlanCompleteEvent {
  plan: TradePlanData
  markdown: string
  chart_url?: string | null
  model_used?: string | null
  cached: boolean
  version?: number | null
  cache_id?: number | null
  created_at?: string | null
  expires_at?: string | null
}

export interface TradePlanStreamHandlers {
  onStatus?: (stage: string, message: string) => void
  onChart?: (chartUrl: string) => void
  onToken?: (text: string) => void
  onPlan?: (payload: TradePlanCompleteEvent) => void
  onError?: (message: string) => void
  onDone?: () => void
}

export async function streamTradePlan(
  ticker: string,
  options: { date?: string; force?: boolean; signal?: AbortSignal } = {},
  handlers: TradePlanStreamHandlers = {},
): Promise<void> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
  }
  if (API_TOKEN) {
    headers['X-API-Key'] = API_TOKEN
    headers['Authorization'] = `Bearer ${API_TOKEN}`
  }

  const res = await fetch(`${BASE}/api/research/trade-plan/stream`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      ticker,
      date: options.date || null,
      force: Boolean(options.force),
    }),
    signal: options.signal,
  })

  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const errBody = await res.json()
      detail = errBody?.detail || errBody?.error || detail
    } catch { /* ignore */ }
    handlers.onError?.(detail)
    return
  }

  if (!res.body) {
    handlers.onError?.('Streaming response body unavailable')
    return
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  const dispatchFrame = (frame: string) => {
    let eventName = 'message'
    const dataLines: string[] = []
    for (const line of frame.split(/\r?\n/)) {
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim()
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trim())
      }
    }
    if (dataLines.length === 0) return
    const rawData = dataLines.join('\n')
    try {
      const parsed = JSON.parse(rawData)
      if (eventName === 'status') {
        handlers.onStatus?.(parsed.stage ?? 'working', parsed.message ?? '')
      } else if (eventName === 'chart' && parsed.chart_url) {
        handlers.onChart?.(parsed.chart_url)
      } else if (eventName === 'token' && typeof parsed.text === 'string') {
        handlers.onToken?.(parsed.text)
      } else if (eventName === 'plan') {
        handlers.onPlan?.(parsed as TradePlanCompleteEvent)
      } else if (eventName === 'error') {
        handlers.onError?.(parsed.message ?? 'Streaming error')
      } else if (eventName === 'done') {
        handlers.onDone?.()
      }
    } catch {
      // Ignore malformed keepalive chunks
    }
  }

  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const parts = buffer.split(/\r?\n\r?\n/)
    buffer = parts.pop() ?? ''
    for (const part of parts) {
      if (part.trim()) dispatchFrame(part)
    }
  }
  if (buffer.trim()) {
    dispatchFrame(buffer)
  }
}

export const getJobStatus = (jobId: string) =>
  api.get<LLMJob>(`/api/jobs/${jobId}`).then(r => r.data)

export const getResearchHistory = (ticker: string, type?: string, limit = 50) =>
  api.get<CachedReport[]>('/api/research/history', { params: { ticker, type, limit } }).then(r => r.data)

export const getCachedReport = (id: number) =>
  api.get<CachedReport>(`/api/research/history/${id}`).then(r => r.data)

export const getResearchExportUrl = (id: number) =>
  `${BASE}/api/research/export/${id}`

export const chartImageUrl = (imagePath: string) => {
  const baseUrl = `${BASE}/storage/charts/${imagePath.split('/charts/').pop()}`
  return API_TOKEN ? `${baseUrl}?token=${encodeURIComponent(API_TOKEN)}` : baseUrl
}

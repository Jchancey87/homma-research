'use client'

import React, { useState, useEffect, useCallback, useRef } from 'react'
import { getTapeCoach, TapeCoachData } from '@/lib/api'
import {
  Volume2,
  VolumeX,
  RefreshCw,
  Zap,
  Shield,
  Layers,
  ArrowUpRight,
  Sparkles,
  AlertTriangle,
  Play
} from 'lucide-react'

interface TapeCoachWidgetProps {
  initialTicker?: string
  autoRefresh?: boolean
}

export default function TapeCoachWidget({
  initialTicker = 'CRE',
  autoRefresh = true
}: TapeCoachWidgetProps) {
  const [ticker, setTicker] = useState<string>(initialTicker)
  const [inputTicker, setInputTicker] = useState<string>(initialTicker)
  const [data, setData] = useState<TapeCoachData | null>(null)
  const [loading, setLoading] = useState<boolean>(false)
  const [voiceEnabled, setVoiceEnabled] = useState<boolean>(false)
  const [lastSpoken, setLastSpoken] = useState<string>('')
  const audioContextRef = useRef<AudioContext | null>(null)

  // Voice synthesis helper
  const speakText = useCallback((text: string) => {
    if (typeof window === 'undefined' || !('speechSynthesis' in window)) return
    try {
      window.speechSynthesis.cancel() // Stop previous speech
      const utterance = new SpeechSynthesisUtterance(text)
      utterance.rate = 1.05
      utterance.pitch = 1.0
      window.speechSynthesis.speak(utterance)
    } catch (err) {
      console.warn('Speech synthesis error:', err)
    }
  }, [])

  // Dynamic chime
  const playAlertChime = useCallback(() => {
    try {
      if (!audioContextRef.current) {
        audioContextRef.current = new (window.AudioContext || (window as any).webkitAudioContext)()
      }
      const ctx = audioContextRef.current
      if (ctx.state === 'suspended') {
        ctx.resume()
      }
      const osc = ctx.createOscillator()
      const gain = ctx.createGain()
      osc.type = 'triangle'
      osc.frequency.setValueAtTime(587.33, ctx.currentTime) // D5
      osc.frequency.exponentialRampToValueAtTime(880, ctx.currentTime + 0.15) // A5
      gain.gain.setValueAtTime(0.12, ctx.currentTime)
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.25)
      osc.connect(gain)
      gain.connect(ctx.destination)
      osc.start()
      osc.stop(ctx.currentTime + 0.25)
    } catch {}
  }, [])

  const fetchTape = useCallback(async (sym: string, force = false) => {
    if (!sym) return
    setLoading(true)
    try {
      const res = await getTapeCoach(sym.toUpperCase(), force)
      if (res) {
        setData(res)
        if (voiceEnabled && res.callout && res.callout !== lastSpoken) {
          playAlertChime()
          speakText(res.callout)
          setLastSpoken(res.callout)
        }
      }
    } catch (err) {
      console.error('Failed to fetch tape coach:', err)
    } finally {
      setLoading(false)
    }
  }, [voiceEnabled, lastSpoken, playAlertChime, speakText])

  useEffect(() => {
    fetchTape(ticker, false)
  }, [ticker, fetchTape])

  // Periodic refresh if enabled (every 20s)
  useEffect(() => {
    if (!autoRefresh) return
    const interval = setInterval(() => {
      fetchTape(ticker, true)
    }, 20000)
    return () => clearInterval(interval)
  }, [autoRefresh, ticker, fetchTape])

  const handleTickerSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    const clean = inputTicker.trim().toUpperCase()
    if (clean && clean !== ticker) {
      setTicker(clean)
    }
  }

  // Label styling
  const getBadgeStyle = (label: string) => {
    switch (label) {
      case 'BULL_FLAG_COILING':
        return 'border-[#00ff00]/40 text-[#00ff00] bg-[#00ff00]/10'
      case 'PSYCH_WALL_PRESSURE':
        return 'border-amber-500/40 text-amber-400 bg-amber-500/10'
      case 'VWAP_RECLAIM':
        return 'border-cyan-500/40 text-cyan-400 bg-cyan-500/10'
      case 'MICRO_PULLBACK_HOLD':
        return 'border-emerald-500/40 text-emerald-400 bg-emerald-500/10'
      case 'EXTENDED_WARNING':
        return 'border-[#ff003c]/40 text-[#ff003c] bg-[#ff003c]/10'
      default:
        return 'border-[#262626] text-gray-400 bg-[#141414]'
    }
  }

  return (
    <div className="bg-[#050505] border border-[#262626] p-3 font-mono space-y-2.5">
      {/* Header bar */}
      <div className="flex items-center justify-between border-b border-[#1a1a1a] pb-2">
        <div className="flex items-center gap-2">
          <div className="flex items-center gap-1.5 text-xs font-bold text-white uppercase tracking-wider">
            <Sparkles size={13} className="text-[#00ff00]" />
            <span>Warrior AI Tape Reader</span>
          </div>
          {data && (
            <span
              className={`text-[10px] px-1.5 py-0.5 border uppercase font-bold tracking-wider ${getBadgeStyle(
                data.setup_label
              )}`}
            >
              {data.setup_label.replace(/_/g, ' ')}
            </span>
          )}
        </div>

        {/* Controls */}
        <div className="flex items-center gap-2">
          {/* Ticker switcher */}
          <form onSubmit={handleTickerSubmit} className="flex items-center">
            <input
              type="text"
              value={inputTicker}
              onChange={(e) => setInputTicker(e.target.value.toUpperCase())}
              placeholder="TICKER"
              className="w-16 bg-black border border-[#262626] px-1.5 py-0.5 text-xs text-white text-center font-bold focus:outline-none focus:border-[#00ff00]"
            />
          </form>

          {/* Voice toggle */}
          <button
            onClick={() => {
              const next = !voiceEnabled
              setVoiceEnabled(next)
              if (next && data?.callout) {
                speakText(data.callout)
              }
            }}
            title={voiceEnabled ? 'Mute AI Voice Coach' : 'Enable Live Voice Callouts'}
            className={`flex items-center gap-1 px-2 py-0.5 text-[10px] uppercase border transition-colors ${
              voiceEnabled
                ? 'border-[#00ff00] text-[#00ff00] bg-[#00ff00]/10 font-bold'
                : 'border-[#262626] text-gray-500 hover:text-white bg-black'
            }`}
          >
            {voiceEnabled ? <Volume2 size={11} /> : <VolumeX size={11} />}
            <span>{voiceEnabled ? 'Voice ON' : 'Voice OFF'}</span>
          </button>

          {/* Manual refresh */}
          <button
            onClick={() => fetchTape(ticker, true)}
            disabled={loading}
            className="p-1 border border-[#262626] bg-black text-gray-400 hover:text-white transition-colors"
            title="Refresh Tape Analysis"
          >
            <RefreshCw size={11} className={loading ? 'animate-spin text-[#00ff00]' : ''} />
          </button>
        </div>
      </div>

      {/* Main content body */}
      {data ? (
        <div className="space-y-2">
          {/* Coach Callout quote */}
          <div className="bg-[#0a0a0a] border border-[#1a1a1a] p-2.5 relative">
            <div className="flex items-start justify-between gap-2">
              <p className="text-xs text-gray-200 leading-relaxed font-mono">
                <span className="text-[#00ff00] font-bold mr-1.5">“</span>
                {data.callout}
                <span className="text-[#00ff00] font-bold ml-1.5">”</span>
              </p>
              <button
                onClick={() => speakText(data.callout)}
                className="shrink-0 text-gray-500 hover:text-[#00ff00] transition-colors p-0.5"
                title="Speak Callout"
              >
                <Play size={11} />
              </button>
            </div>

            {/* Actionable play strip */}
            {data.actionable_play && (
              <div className="mt-2 pt-1.5 border-t border-[#1a1a1a] flex items-center gap-1.5 text-[11px] text-amber-400">
                <Zap size={11} className="shrink-0 text-amber-400" />
                <span className="font-bold uppercase tracking-wider text-[10px] text-gray-400">Play:</span>
                <span>{data.actionable_play}</span>
              </div>
            )}
          </div>

          {/* Micro-metrics pill grid */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-1.5 text-[10px]">
            {/* Last Price & Psych Wall */}
            <div className="bg-[#0a0a0a] border border-[#1a1a1a] p-1.5 flex flex-col justify-between">
              <span className="text-gray-500 uppercase text-[9px]">Psych Wall</span>
              <div className="flex items-baseline justify-between mt-0.5">
                <span className="text-white font-bold">${data.psych_wall.toFixed(2)}</span>
                <span className="text-amber-400 font-bold">+{data.dist_to_psych_cents}¢</span>
              </div>
            </div>

            {/* 1m 9-EMA */}
            <div className="bg-[#0a0a0a] border border-[#1a1a1a] p-1.5 flex flex-col justify-between">
              <span className="text-gray-500 uppercase text-[9px]">1m 9 EMA</span>
              <div className="flex items-baseline justify-between mt-0.5">
                <span className="text-white font-bold">${data.ema9.toFixed(2)}</span>
                <span
                  className={`font-bold ${
                    data.dist_to_ema9_pct >= 0 ? 'text-[#00ff00]' : 'text-[#ff003c]'
                  }`}
                >
                  {data.dist_to_ema9_pct >= 0 ? '+' : ''}
                  {data.dist_to_ema9_pct.toFixed(1)}%
                </span>
              </div>
            </div>

            {/* Pullback count & Dry-up */}
            <div className="bg-[#0a0a0a] border border-[#1a1a1a] p-1.5 flex flex-col justify-between">
              <span className="text-gray-500 uppercase text-[9px]">Pullback / Dry-up</span>
              <div className="flex items-baseline justify-between mt-0.5">
                <span className="text-white font-bold">{data.pullback_count} Red</span>
                <span className="text-cyan-400 font-bold">
                  {data.vol_dryup_pct > 0 ? `-${data.vol_dryup_pct}% Vol` : 'Normal'}
                </span>
              </div>
            </div>

            {/* Tape Velocity & VWAP */}
            <div className="bg-[#0a0a0a] border border-[#1a1a1a] p-1.5 flex flex-col justify-between">
              <span className="text-gray-500 uppercase text-[9px]">VWAP / Velocity</span>
              <div className="flex items-baseline justify-between mt-0.5">
                <span className="text-gray-400 font-bold">${data.vwap.toFixed(2)}</span>
                <span
                  className={`uppercase font-bold text-[9px] ${
                    data.tape_velocity === 'surging_green'
                      ? 'text-[#00ff00]'
                      : data.tape_velocity === 'surging_red'
                      ? 'text-[#ff003c]'
                      : 'text-gray-400'
                  }`}
                >
                  {data.tape_velocity.replace(/_/g, ' ')}
                </span>
              </div>
            </div>
          </div>
        </div>
      ) : (
        <div className="py-6 flex items-center justify-center text-xs text-gray-500">
          {loading ? 'Analyzing tape...' : 'No tape data available'}
        </div>
      )}
    </div>
  )
}

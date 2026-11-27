'use client'

import React, { useEffect, useMemo, useRef, useState } from 'react'
import { useRouter } from 'next/navigation'
import {
  BellOff,
  BellRing,
  Bookmark,
  BookOpen,
  Flame,
  LayoutDashboard,
  PanelRightOpen,
  Search,
  ShieldAlert,
  Terminal,
  Zap,
  type LucideIcon,
} from 'lucide-react'
import { addToWatchlist, triggerDilutionScan } from '@/lib/api'
import { useTerminalWorkspace } from './TerminalWorkspaceProvider'

interface PaletteItem {
  id: string
  label: string
  hint?: string
  group: 'Ticker Action' | 'Workspace' | 'Command'
  icon: LucideIcon
  accent?: string
  run: () => void | Promise<void>
}

const TICKER_REGEX = /^[A-Z]{1,6}$/

export default function CommandPalette() {
  const router = useRouter()
  const {
    paletteOpen,
    closePalette,
    openTickerDrawer,
    alertsMuted,
    toggleAlertsMuted,
  } = useTerminalWorkspace()

  const [query, setQuery] = useState('')
  const [selectedIdx, setSelectedIdx] = useState(0)
  const [feedback, setFeedback] = useState<string | null>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (paletteOpen) {
      setQuery('')
      setSelectedIdx(0)
      setFeedback(null)
      setTimeout(() => inputRef.current?.focus(), 10)
    }
  }, [paletteOpen])

  const trimmedUpper = query.trim().toUpperCase()
  const looksLikeTicker = TICKER_REGEX.test(trimmedUpper)

  const items: PaletteItem[] = useMemo(() => {
    const list: PaletteItem[] = []

    if (looksLikeTicker) {
      list.push(
        {
          id: `drawer-${trimmedUpper}`,
          label: `Inspect ${trimmedUpper} in Ticker Drawer`,
          hint: 'Chart + MTF S/R + Tape Coach + Trade Plan',
          group: 'Ticker Action',
          icon: PanelRightOpen,
          accent: 'text-[#00f0ff]',
          run: () => {
            closePalette()
            openTickerDrawer(trimmedUpper)
          },
        },
        {
          id: `trade-plan-${trimmedUpper}`,
          label: `Launch 1-Click AI Trade Plan for ${trimmedUpper}`,
          hint: 'Live SSE Stream',
          group: 'Ticker Action',
          icon: Zap,
          accent: 'text-[#00ff00]',
          run: () => {
            closePalette()
            router.push(`/research?ticker=${trimmedUpper}&autorun=1`)
          },
        },
        {
          id: `watchlist-${trimmedUpper}`,
          label: `Add ${trimmedUpper} to Watchlist`,
          hint: 'POST /api/watchlist',
          group: 'Ticker Action',
          icon: Bookmark,
          accent: 'text-amber-400',
          run: async () => {
            try {
              await addToWatchlist({ ticker: trimmedUpper })
              setFeedback(`Added ${trimmedUpper} to Watchlist`)
              setTimeout(() => closePalette(), 500)
            } catch {
              setFeedback(`Failed to add ${trimmedUpper} to Watchlist`)
            }
          },
        },
      )
    }

    const staticItems: PaletteItem[] = [
      {
        id: 'toggle-mute',
        label: alertsMuted ? 'Unmute Live Alerts (Audio & Toasts)' : 'Mute Live Alerts (Audio & Toasts)',
        hint: alertsMuted ? 'Currently MUTED' : 'Currently LIVE',
        group: 'Command',
        icon: alertsMuted ? BellRing : BellOff,
        accent: alertsMuted ? 'text-[#00ff00]' : 'text-amber-400',
        run: () => {
          toggleAlertsMuted()
          closePalette()
        },
      },
      {
        id: 'dilution-scan',
        label: 'Run Pre-Market SEC / PIPE Dilution Scan (Top 20)',
        hint: 'Populates pipe_filings + screener badges',
        group: 'Command',
        icon: ShieldAlert,
        accent: 'text-rose-400',
        run: async () => {
          setFeedback('Scanning top 20 gappers for S-3/424B5/PIPE filings…')
          try {
            const res = await triggerDilutionScan(20, false)
            setFeedback(`Scanned ${res.scanned} tickers — ${res.flagged} dilution flag(s)`)
            setTimeout(() => closePalette(), 1200)
          } catch {
            setFeedback('Dilution scan failed')
          }
        },
      },
      {
        id: 'nav-terminal',
        label: 'Go to Terminal',
        hint: '/',
        group: 'Workspace',
        icon: LayoutDashboard,
        run: () => { closePalette(); router.push('/') },
      },
      {
        id: 'nav-scanner',
        label: 'Go to MTF S/R Scanner',
        hint: '/scanner',
        group: 'Workspace',
        icon: Flame,
        run: () => { closePalette(); router.push('/scanner') },
      },
      {
        id: 'nav-research',
        label: 'Go to AI Research & Trade Plan',
        hint: '/research',
        group: 'Workspace',
        icon: Search,
        run: () => { closePalette(); router.push('/research') },
      },
      {
        id: 'nav-alerts',
        label: 'Go to Alerts Journal',
        hint: '/alerts',
        group: 'Workspace',
        icon: BookOpen,
        run: () => { closePalette(); router.push('/alerts') },
      },
      {
        id: 'nav-alert-review',
        label: 'Go to Alert Review Scorecard',
        hint: '/alert-review',
        group: 'Workspace',
        icon: BookOpen,
        run: () => { closePalette(); router.push('/alert-review') },
      },
      {
        id: 'nav-continuation',
        label: 'Go to Continuation Journal',
        hint: '/continuation',
        group: 'Workspace',
        icon: BookOpen,
        run: () => { closePalette(); router.push('/continuation') },
      },
      {
        id: 'nav-watchlist',
        label: 'Go to Watchlist',
        hint: '/watchlist',
        group: 'Workspace',
        icon: Bookmark,
        run: () => { closePalette(); router.push('/watchlist') },
      },
    ]

    const q = query.trim().toLowerCase()
    const filteredStatic = q
      ? staticItems.filter(
          (i) =>
            i.label.toLowerCase().includes(q) ||
            (i.hint && i.hint.toLowerCase().includes(q)) ||
            i.group.toLowerCase().includes(q),
        )
      : staticItems

    return [...list, ...filteredStatic]
  }, [looksLikeTicker, trimmedUpper, query, alertsMuted, closePalette, openTickerDrawer, router, toggleAlertsMuted])

  useEffect(() => {
    setSelectedIdx(0)
  }, [query])

  if (!paletteOpen) return null

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setSelectedIdx((prev) => (items.length ? (prev + 1) % items.length : 0))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setSelectedIdx((prev) => (items.length ? (prev - 1 + items.length) % items.length : 0))
    } else if (e.key === 'Enter' && items[selectedIdx]) {
      e.preventDefault()
      items[selectedIdx].run()
    }
  }

  return (
    <div
      className="fixed inset-0 z-[90] bg-black/75 flex items-start justify-center pt-[12vh] px-4"
      onClick={closePalette}
      role="dialog"
      aria-modal="true"
      aria-label="Command Palette"
    >
      <div
        className="w-full max-w-xl bg-[#0a0d12] border border-[#2b323e] shadow-2xl overflow-hidden font-mono"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={handleKeyDown}
      >
        {/* Input Row */}
        <div className="flex items-center gap-2.5 px-3.5 py-3 border-b border-[#222933] bg-[#06080b]">
          <Terminal size={15} className="text-[#00ff00] shrink-0" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Type ticker (e.g. NVDA) or command (mute, scanner, dilution)…"
            className="flex-1 bg-transparent text-white text-sm focus:outline-none placeholder:text-gray-600"
          />
          <kbd className="text-[10px] px-1.5 py-0.5 bg-[#12161c] border border-[#2b323e] text-gray-500">
            ESC
          </kbd>
        </div>

        {/* Feedback bar */}
        {feedback && (
          <div className="px-3.5 py-1.5 bg-emerald-950/30 border-b border-[#00ff00]/30 text-[11px] text-[#00ff00]">
            {feedback}
          </div>
        )}

        {/* Results */}
        <div className="max-h-[380px] overflow-y-auto divide-y divide-[#151a22]">
          {items.length === 0 ? (
            <div className="px-4 py-8 text-center text-xs text-gray-500">
              No matching commands. Enter a ticker symbol to inspect or launch an AI Trade Plan.
            </div>
          ) : (
            items.map((item, idx) => {
              const Icon = item.icon
              const active = idx === selectedIdx
              return (
                <button
                  key={item.id}
                  onMouseEnter={() => setSelectedIdx(idx)}
                  onClick={() => item.run()}
                  className={`w-full flex items-center justify-between gap-3 px-3.5 py-2.5 text-left transition-colors ${
                    active ? 'bg-[#141b24] text-white' : 'text-gray-300 hover:bg-[#10151c]'
                  }`}
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <Icon size={14} className={item.accent ?? 'text-gray-400'} />
                    <div className="min-w-0">
                      <div className="text-xs font-bold truncate">{item.label}</div>
                      {item.hint && (
                        <div className="text-[10px] text-gray-500 truncate">{item.hint}</div>
                      )}
                    </div>
                  </div>
                  <span className="text-[9px] uppercase tracking-wider px-1.5 py-0.5 border border-[#262d38] text-gray-500 shrink-0">
                    {item.group}
                  </span>
                </button>
              )
            })
          )}
        </div>

        {/* Footer hints */}
        <div className="flex items-center justify-between px-3.5 py-1.5 bg-[#06080b] border-t border-[#222933] text-[10px] text-gray-500">
          <span>↑↓ Navigate · ↵ Run · ESC Close</span>
          <span>⌘K or / anytime</span>
        </div>
      </div>
    </div>
  )
}

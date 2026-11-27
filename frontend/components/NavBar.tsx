'use client'

import { useState, useEffect, useCallback } from 'react'
import Link from 'next/link'
import { usePathname } from 'next/navigation'
import {
  BarChart2,
  LayoutDashboard,
  Search,
  Bookmark,
  BookOpen,
  ChevronDown,
  Settings,
  Menu,
  X,
  Flame,
  AlertTriangle,
  RefreshCw,
  BellOff,
  BellRing,
  Command,
} from 'lucide-react'
import { getIntegrationHealth, IntegrationHealth } from '@/lib/api'
import { useTerminalWorkspace } from './TerminalWorkspaceProvider'

// Consolidated 5-workspace architecture:
// 1. Terminal (/)  2. Scanner (/scanner)  3. Research (/research)  4. Journals  5. Watchlist (/watchlist)
const primaryJournalLinks = [
  { href: '/alerts',       label: 'Alerts Journal' },
  { href: '/alert-review', label: 'Alert Review' },
  { href: '/continuation', label: 'Continuation' },
]

const secondaryJournalLinks = [
  { href: '/history',      label: 'Command Center' },
  { href: '/gainers',      label: 'Daily Gainers' },
  { href: '/daily-charts', label: 'Daily Charts' },
  { href: '/charts',       label: 'Chart Captures' },
  { href: '/observations', label: 'Observations' },
  { href: '/rss',          label: 'RSS Curation' },
  { href: '/alert-config', label: 'Alert Config' },
]

const allJournalLinks = [...primaryJournalLinks, ...secondaryJournalLinks]

export default function NavBar() {
  const path = usePathname()
  const { openPalette, alertsMuted, toggleAlertsMuted } = useTerminalWorkspace()

  const [menuOpen, setMenuOpen] = useState(false)
  const [journalsOpen, setJournalsOpen] = useState(false)
  const [health, setHealth] = useState<IntegrationHealth | null>(null)
  const [healthError, setHealthError] = useState<string | null>(null)

  const fetchHealth = useCallback(async () => {
    try {
      const data = await getIntegrationHealth()
      setHealth(data)
      setHealthError(null)
    } catch {
      setHealthError('Backend health endpoint unreachable — live data & alerts may be offline.')
    }
  }, [])

  useEffect(() => {
    fetchHealth()
    const timer = setInterval(fetchHealth, 60_000)
    return () => clearInterval(timer)
  }, [fetchHealth])

  useEffect(() => {
    if (!journalsOpen) return
    const handleOutsideClick = () => setJournalsOpen(false)
    window.addEventListener('click', handleOutsideClick)
    return () => window.removeEventListener('click', handleOutsideClick)
  }, [journalsOpen])

  const getLinkClass = (isActive: boolean) => {
    return `flex items-center gap-1.5 font-mono text-[11px] uppercase tracking-wider px-3 py-1.5 border rounded-none transition-all duration-150 ${
      isActive
        ? 'border-border-strong text-text-primary bg-hover border-b-2 border-b-info-custom font-bold shadow-sm'
        : 'border-transparent text-text-secondary hover:text-text-primary hover:bg-raised hover:border-border-subtle'
    }`
  }

  const getDropdownItemClass = (isActive: boolean) => {
    return `block w-full text-left font-mono text-[11px] uppercase tracking-wider px-3 py-1.5 border rounded-none transition-all duration-150 ${
      isActive
        ? 'border-border-strong text-text-primary bg-hover border-l-2 border-l-info-custom font-bold'
        : 'border-transparent text-text-secondary hover:text-text-primary hover:bg-hover hover:border-border-subtle'
    }`
  }

  const getMobileLinkClass = (isActive: boolean) => {
    return `flex items-center gap-2.5 w-full font-mono text-[11px] uppercase tracking-wider px-3 py-2 border rounded-none transition-all duration-150 ${
      isActive
        ? 'border-border-strong text-text-primary bg-hover border-l-2 border-l-info-custom font-bold'
        : 'border-transparent text-text-secondary hover:text-text-primary hover:border-border-subtle'
    }`
  }

  return (
    <nav className="bg-panel border-b border-border-subtle sticky top-0 z-50 shadow-sm">
      <div className="max-w-screen-2xl mx-auto px-4">
        <div className="flex items-center justify-between h-14">

          <div className="flex items-center gap-6">
            {/* Brand */}
            <Link href="/" className="flex items-center gap-2 hover:opacity-80 transition-opacity">
              <BarChart2 className="text-green-custom" size={20} />
              <span className="font-mono font-bold text-white text-sm uppercase tracking-widest">Homma</span>
            </Link>

            {/* 5 Focused Top-Level Workspaces */}
            <div className="hidden lg:flex items-center gap-1.5">
              {/* 1. Terminal */}
              <Link href="/" className={getLinkClass(path === '/')}>
                <LayoutDashboard size={14} />
                Terminal
              </Link>

              {/* 2. Scanner */}
              <Link href="/scanner" className={getLinkClass(path === '/scanner')}>
                <Flame size={14} />
                Scanner
              </Link>

              {/* 3. Research */}
              <Link href="/research" className={getLinkClass(path === '/research')}>
                <Search size={14} />
                Research
              </Link>

              {/* 4. Journals */}
              <div className="relative">
                <button
                  onClick={(e) => {
                    e.stopPropagation()
                    setJournalsOpen(!journalsOpen)
                  }}
                  className={getLinkClass(allJournalLinks.some(link => path === link.href))}
                >
                  <BookOpen size={14} />
                  Journals
                  <ChevronDown size={10} className="opacity-60" />
                </button>
                {journalsOpen && (
                  <div className="absolute left-0 mt-1 w-52 bg-panel border border-border-subtle z-50 flex flex-col p-1 gap-0.5 shadow-xl">
                    <div className="px-2.5 py-1 font-mono text-[9px] uppercase tracking-widest text-text-muted">
                      Core Journals
                    </div>
                    {primaryJournalLinks.map(({ href, label }) => (
                      <Link
                        key={href}
                        href={href}
                        onClick={() => setJournalsOpen(false)}
                        className={getDropdownItemClass(path === href)}
                      >
                        {label}
                      </Link>
                    ))}
                    <div className="border-t border-border-subtle my-1" />
                    <div className="px-2.5 py-1 font-mono text-[9px] uppercase tracking-widest text-text-muted">
                      Archives &amp; Tools
                    </div>
                    {secondaryJournalLinks.map(({ href, label }) => (
                      <Link
                        key={href}
                        href={href}
                        onClick={() => setJournalsOpen(false)}
                        className={getDropdownItemClass(path === href)}
                      >
                        {label}
                      </Link>
                    ))}
                  </div>
                )}
              </div>

              {/* 5. Watchlist */}
              <Link href="/watchlist" className={getLinkClass(path === '/watchlist')}>
                <Bookmark size={14} />
                Watchlist
              </Link>
            </div>
          </div>

          {/* Right Utility Cluster (Dark-Only Terminal: Command Palette, Alert Mute, Settings) */}
          <div className="flex items-center gap-1.5">
            {/* Global Cmd+K / '/' Palette Trigger */}
            <button
              onClick={openPalette}
              className="flex items-center gap-1.5 px-2.5 py-1 border border-border-subtle bg-raised hover:bg-hover hover:border-border-strong font-mono text-[11px] text-text-secondary hover:text-white transition-colors"
              aria-label="Open Command Palette"
              title="Command Palette (⌘K or /)"
            >
              <Command size={12} className="text-green-custom" />
              <span className="hidden sm:inline">Search / Run</span>
              <kbd className="text-[9px] px-1 py-0.5 bg-black border border-border-subtle text-text-muted">⌘K</kbd>
            </button>

            {/* Alert Mute Toggle */}
            <button
              onClick={toggleAlertsMuted}
              className={`p-1.5 border bg-panel rounded-none transition-all duration-150 ${
                alertsMuted
                  ? 'border-amber-500/40 text-amber-400 bg-amber-950/20'
                  : 'border-transparent text-text-secondary hover:text-text-primary hover:bg-hover hover:border-border-subtle'
              }`}
              aria-label={alertsMuted ? 'Unmute alerts' : 'Mute alerts'}
              title={alertsMuted ? 'Alerts muted — click to unmute' : 'Mute alert audio & toasts'}
            >
              {alertsMuted ? <BellOff size={15} /> : <BellRing size={15} />}
            </button>

            {/* Settings Cog */}
            <Link
              href="/alert-config"
              className={`hidden lg:flex p-1.5 border bg-panel rounded-none transition-all duration-150 ${
                path === '/alert-config'
                  ? 'border-border-strong text-text-primary bg-hover border-b-2 border-b-info-custom font-bold'
                  : 'border-transparent text-text-secondary hover:text-text-primary hover:bg-hover hover:border-border-subtle'
              }`}
              aria-label="Alert Settings"
            >
              <Settings size={15} />
            </Link>

            {/* Mobile Hamburger */}
            <button
              onClick={() => setMenuOpen(!menuOpen)}
              className="lg:hidden p-1.5 border border-border-subtle text-text-secondary hover:text-text-primary hover:border-border-strong bg-panel hover:bg-hover rounded-none transition-all duration-150"
              aria-label="Toggle navigation menu"
            >
              {menuOpen ? <X size={16} /> : <Menu size={16} />}
            </button>
          </div>
        </div>

        {/* Mobile Navigation Drawer */}
        {menuOpen && (
          <div className="lg:hidden bg-panel border-t border-border-subtle py-2 space-y-2">
            <Link href="/" onClick={() => setMenuOpen(false)} className={getMobileLinkClass(path === '/')}>
              <LayoutDashboard size={14} /> Terminal
            </Link>
            <Link href="/scanner" onClick={() => setMenuOpen(false)} className={getMobileLinkClass(path === '/scanner')}>
              <Flame size={14} /> Scanner
            </Link>
            <Link href="/research" onClick={() => setMenuOpen(false)} className={getMobileLinkClass(path === '/research')}>
              <Search size={14} /> Research
            </Link>
            <Link href="/watchlist" onClick={() => setMenuOpen(false)} className={getMobileLinkClass(path === '/watchlist')}>
              <Bookmark size={14} /> Watchlist
            </Link>

            <div>
              <div className="px-3 py-1 font-mono text-[9px] uppercase tracking-widest text-text-muted font-semibold border-b border-border-subtle mb-1">
                JOURNALS
              </div>
              <div className="space-y-0.5">
                {allJournalLinks.map(({ href, label }) => (
                  <Link
                    key={href}
                    href={href}
                    onClick={() => setMenuOpen(false)}
                    className={getMobileLinkClass(path === href)}
                  >
                    {label}
                  </Link>
                ))}
              </div>
            </div>
          </div>
        )}
      </div>

      {/* Persistent Integration & Schwab OAuth Token Warning Banner */}
      {(healthError || (health && (health.overall_status !== 'ok' || health.schwab_token.hours_remaining < 24))) && (
        <div
          role="alert"
          className={`border-t px-4 py-1.5 font-mono text-[11px] flex items-center justify-between gap-3 ${
            healthError || health?.overall_status === 'degraded' || (health?.schwab_token.hours_remaining ?? 0) <= 0
              ? 'bg-red-950/90 border-red-700/80 text-red-200'
              : 'bg-amber-950/90 border-amber-700/80 text-amber-200'
          }`}
        >
          <div className="max-w-screen-2xl mx-auto w-full flex items-center justify-between gap-3 flex-wrap">
            <div className="flex items-center gap-2 min-w-0">
              <AlertTriangle size={14} className="shrink-0" />
              <span className="font-bold uppercase tracking-wider shrink-0">
                {healthError ? 'API OFFLINE' : health?.overall_status === 'degraded' ? 'SERVICE DEGRADED' : 'SYSTEM WARNING'}
              </span>
              <span className="truncate">
                {healthError
                  ? healthError
                  : (health?.alerts && health.alerts.length > 0
                      ? health.alerts.join(' · ')
                      : `Schwab OAuth token expires in ${health?.schwab_token.hours_remaining.toFixed(1)}h`)}
              </span>
            </div>
            <div className="flex items-center gap-3 shrink-0">
              {health && !healthError && (
                <span className="text-[10px] opacity-90 uppercase">
                  Schwab Token: {health.schwab_token.exists ? `${health.schwab_token.hours_remaining.toFixed(1)}h left` : 'MISSING'}
                </span>
              )}
              <button
                onClick={fetchHealth}
                className="flex items-center gap-1 px-2 py-0.5 border border-current/30 hover:bg-white/10 transition-colors uppercase text-[10px]"
                aria-label="Refresh integration health"
              >
                <RefreshCw size={10} />
                Retry
              </button>
            </div>
          </div>
        </div>
      )}
    </nav>
  )
}

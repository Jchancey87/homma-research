'use client'

import React, { createContext, useCallback, useContext, useEffect, useState } from 'react'
import { LiveGainerRow } from '@/lib/api'
import CommandPalette from './CommandPalette'
import TickerWorkspaceDrawer from './TickerWorkspaceDrawer'

export const ALERTS_MUTE_STORAGE_KEY = 'homma-alerts-muted'
export const ALERTS_MUTE_EVENT = 'homma-alerts-mute-changed'

export interface DrawerTickerContext {
  ticker: string
  row?: Partial<LiveGainerRow>
}

interface TerminalWorkspaceContextValue {
  paletteOpen: boolean
  openPalette: () => void
  closePalette: () => void
  drawerContext: DrawerTickerContext | null
  openTickerDrawer: (ticker: string, row?: Partial<LiveGainerRow>) => void
  closeTickerDrawer: () => void
  alertsMuted: boolean
  toggleAlertsMuted: () => void
}

const TerminalWorkspaceContext = createContext<TerminalWorkspaceContextValue>({
  paletteOpen: false,
  openPalette: () => {},
  closePalette: () => {},
  drawerContext: null,
  openTickerDrawer: () => {},
  closeTickerDrawer: () => {},
  alertsMuted: false,
  toggleAlertsMuted: () => {},
})

export function useTerminalWorkspace() {
  return useContext(TerminalWorkspaceContext)
}

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  const tag = target.tagName.toLowerCase()
  if (tag === 'input' || tag === 'textarea' || tag === 'select') return true
  if (target.isContentEditable) return true
  return false
}

export default function TerminalWorkspaceProvider({ children }: { children: React.ReactNode }) {
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [drawerContext, setDrawerContext] = useState<DrawerTickerContext | null>(null)
  const [alertsMuted, setAlertsMuted] = useState(false)

  useEffect(() => {
    try {
      const saved = localStorage.getItem(ALERTS_MUTE_STORAGE_KEY)
      if (saved === 'true') setAlertsMuted(true)
    } catch { /* ignore */ }
  }, [])

  const openPalette = useCallback(() => setPaletteOpen(true), [])
  const closePalette = useCallback(() => setPaletteOpen(false), [])

  const openTickerDrawer = useCallback((ticker: string, row?: Partial<LiveGainerRow>) => {
    const clean = ticker.trim().toUpperCase()
    if (!clean) return
    setDrawerContext({ ticker: clean, row })
  }, [])

  const closeTickerDrawer = useCallback(() => setDrawerContext(null), [])

  const toggleAlertsMuted = useCallback(() => {
    setAlertsMuted((prev) => {
      const next = !prev
      try {
        localStorage.setItem(ALERTS_MUTE_STORAGE_KEY, String(next))
        window.dispatchEvent(new CustomEvent(ALERTS_MUTE_EVENT, { detail: { muted: next } }))
      } catch { /* ignore */ }
      return next
    })
  }, [])

  // Global keyboard shortcuts: Cmd+K / Ctrl+K / '/' opens Command Palette; Esc closes overlays
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setPaletteOpen((prev) => !prev)
        return
      }
      if (e.key === '/' && !e.metaKey && !e.ctrlKey && !e.altKey && !isEditableTarget(e.target)) {
        e.preventDefault()
        setPaletteOpen(true)
        return
      }
      if (e.key === 'Escape') {
        if (paletteOpen) {
          e.preventDefault()
          setPaletteOpen(false)
        } else if (drawerContext) {
          e.preventDefault()
          setDrawerContext(null)
        }
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [paletteOpen, drawerContext])

  return (
    <TerminalWorkspaceContext.Provider
      value={{
        paletteOpen,
        openPalette,
        closePalette,
        drawerContext,
        openTickerDrawer,
        closeTickerDrawer,
        alertsMuted,
        toggleAlertsMuted,
      }}
    >
      {children}
      <CommandPalette />
      <TickerWorkspaceDrawer />
    </TerminalWorkspaceContext.Provider>
  )
}

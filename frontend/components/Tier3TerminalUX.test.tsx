import { describe, it, expect } from 'vitest'
import fs from 'node:fs'
import path from 'node:path'

describe('Tier 3 Terminal UX & Dark-Only Enforcement', () => {
  it('enforces Dark-Only mode in layout.tsx and removes light/dark toggle from NavBar.tsx', () => {
    const layoutSrc = fs.readFileSync(path.resolve(__dirname, '../app/layout.tsx'), 'utf8')
    const navSrc = fs.readFileSync(path.resolve(__dirname, 'NavBar.tsx'), 'utf8')

    expect(layoutSrc).toContain('className="dark"')
    expect(layoutSrc).not.toContain("localStorage.getItem('theme')")
    expect(layoutSrc).toContain('TerminalWorkspaceProvider')

    expect(navSrc).not.toContain('toggleTheme')
    expect(navSrc).toContain('Terminal')
    expect(navSrc).toContain('Scanner')
    expect(navSrc).toContain('Research')
    expect(navSrc).toContain('Journals')
    expect(navSrc).toContain('Watchlist')
    expect(navSrc).toContain('openPalette')
  })

  it('wires SEC/PIPE dilution badges and slide-over Ticker Workspace Drawer in GainerTable.tsx', () => {
    const tableSrc = fs.readFileSync(path.resolve(__dirname, 'live-gainers/GainerTable.tsx'), 'utf8')
    expect(tableSrc).toContain('openTickerDrawer')
    expect(tableSrc).toContain('dilution_risk_level')
    expect(tableSrc).toContain('dilution_label')
  })

  it('registers Cmd+K and / shortcuts in TerminalWorkspaceProvider', () => {
    const providerSrc = fs.readFileSync(path.resolve(__dirname, 'TerminalWorkspaceProvider.tsx'), 'utf8')
    expect(providerSrc).toContain("e.key.toLowerCase() === 'k'")
    expect(providerSrc).toContain("e.key === '/'")
    expect(providerSrc).toContain('CommandPalette')
    expect(providerSrc).toContain('TickerWorkspaceDrawer')
  })
})

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React, { act } from 'react'
import { createRoot, Root } from 'react-dom/client'
import AlertConfigPage from './page'

const mockGetAlertConfig = vi.fn()
const mockUpdateAlertConfig = vi.fn()
const mockSetAlertKillSwitch = vi.fn()

vi.mock('@/lib/api', () => ({
  getAlertConfig: (...args: unknown[]) => mockGetAlertConfig(...args),
  updateAlertConfig: (...args: unknown[]) => mockUpdateAlertConfig(...args),
  setAlertKillSwitch: (...args: unknown[]) => mockSetAlertKillSwitch(...args),
}))

const BASE_CONFIG = {
  alert_min_pct_increase: 0.03,
  alert_min_time_cooldown_mins: 2,
  tier_1_threshold: 75,
  tier_2_threshold: 45,
  watchlist_presence_weight: 20,
  watchlist_priority_tag_weight: 20,
  catalyst_confirmed_weight: 25,
  catalyst_speculative_weight: 15,
  catalyst_technical_weight: 10,
  float_micro_weight: 20,
  float_low_weight: 15,
  float_mid_weight: 10,
  session_regular_weight: 15,
  session_pre_weight: 10,
  session_post_weight: 5,
  rvol_high_weight: 15,
  rvol_mid_weight: 10,
  rvol_low_weight: 5,
  enabled_alerts: {
    NEAR_HOD_RADAR: true,
    VOLUME_SPIKE: true,
  },
  alerts_disabled: true,
}

describe('AlertConfigPage Master Kill Switch', () => {
  let container: HTMLDivElement
  let root: Root

  beforeEach(() => {
    ;(globalThis as unknown as { React: typeof React }).React = React
    ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    container = document.createElement('div')
    document.body.appendChild(container)
    root = createRoot(container)
    vi.clearAllMocks()
    mockGetAlertConfig.mockResolvedValue({ ...BASE_CONFIG })
    mockSetAlertKillSwitch.mockResolvedValue({ status: 'success', alerts_disabled: false })
  })

  afterEach(async () => {
    await act(async () => {
      root.unmount()
    })
    container.remove()
  })

  it('renders Master Alert Dispatch Kill Switch in disabled state and toggles to LIVE', async () => {
    await act(async () => {
      root.render(React.createElement(AlertConfigPage))
    })
    await act(async () => {
      await Promise.resolve()
    })

    expect(container.textContent).toContain('Master Alert Dispatch Kill Switch')
    expect(container.textContent).toContain('DISABLED')

    const toggleBtn = container.querySelector('button[role="switch"]') as HTMLButtonElement | null
    expect(toggleBtn).not.toBeNull()
    expect(toggleBtn?.getAttribute('aria-checked')).toBe('false')
    expect(toggleBtn?.textContent).toContain('Enable Alerts')

    await act(async () => {
      toggleBtn?.click()
    })
    await act(async () => {
      await Promise.resolve()
    })

    expect(mockSetAlertKillSwitch).toHaveBeenCalledTimes(1)
    expect(mockSetAlertKillSwitch).toHaveBeenCalledWith(false)
    expect(toggleBtn?.getAttribute('aria-checked')).toBe('true')
    expect(toggleBtn?.textContent).toContain('Disable Alerts')
    expect(container.textContent).toContain('LIVE')
    expect(container.textContent).toContain('Live alert dispatch ENABLED')
  })
})

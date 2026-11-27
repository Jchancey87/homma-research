import { createRequire } from 'module'
import { describe, it, expect } from 'vitest'

const require = createRequire(import.meta.url)
const proxy = require('../proxy.js')

describe('frontend/proxy.js security & routing', () => {
  it('routes /ws/* and SSE /api/*/stream to FastAPI and everything else to Next.js', () => {
    expect(proxy.getTarget('/ws/alerts')).toEqual({ host: '127.0.0.1', port: 5000 })
    expect(proxy.getTarget('/api/research/trade-plan/stream')).toEqual({ host: '127.0.0.1', port: 5000 })
    expect(proxy.getTarget('/api/gainers')).toEqual({ host: '127.0.0.1', port: 3001 })
    expect(proxy.getTarget('/')).toEqual({ host: '127.0.0.1', port: 3001 })
  })

  it('validates WebSocket Origin header strictly against allowlist', () => {
    expect(proxy.isAllowedOrigin('https://homma-research.homma.casa', 'homma-research.homma.casa')).toBe(true)
    expect(proxy.isAllowedOrigin('http://localhost:3000', 'localhost:3000')).toBe(true)
    expect(proxy.isAllowedOrigin('http://127.0.0.1:3000', '127.0.0.1:3000')).toBe(true)
    expect(proxy.isAllowedOrigin('https://evil.example.com', 'homma-research.homma.casa')).toBe(false)
    // Spoofed Host matching attacker Origin must still be rejected
    expect(proxy.isAllowedOrigin('https://evil.example.com', 'evil.example.com')).toBe(false)
    expect(proxy.isAllowedOrigin('not-a-url', 'homma-research.homma.casa')).toBe(false)
    expect(proxy.isAllowedOrigin(undefined, 'homma-research.homma.casa')).toBe(true)
    expect(proxy.isAllowedOrigin(undefined, 'evil.example.com')).toBe(false)
    expect(proxy.isAllowedOrigin(undefined, undefined)).toBe(false)
  })

  it('strips spoofed identity headers from untrusted peers and sanitizes CRLF', () => {
    const rawHeaders = {
      host: 'homma-research.homma.casa',
      'x-pangolin-user': 'spoofed-admin',
      'remote-user': 'spoofed',
      'x-proxy-secret': 'leaked',
      'x-forwarded-for': '1.2.3.4',
      'x-forwarded-proto': 'https',
      'x-custom': 'ok\r\nX-Injected: bad',
    }

    const untrusted = proxy.sanitizeForwardHeaders(rawHeaders, '192.168.0.55')
    expect(untrusted['x-pangolin-user']).toBeUndefined()
    expect(untrusted['remote-user']).toBeUndefined()
    expect(untrusted['x-proxy-secret']).toBeUndefined()
    expect(untrusted['x-forwarded-for']).toBeUndefined()
    expect(untrusted['x-forwarded-proto']).toBeUndefined()
    expect(untrusted['x-custom']).toBe('ok X-Injected: bad')

    const trusted = proxy.sanitizeForwardHeaders(rawHeaders, '127.0.0.1')
    expect(trusted['x-pangolin-user']).toBe('spoofed-admin')
    expect(trusted['x-forwarded-proto']).toBe('https')
  })
})

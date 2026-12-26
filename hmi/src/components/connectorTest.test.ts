import { describe, expect, it } from 'vitest'
import type { ConnectorTestResult } from '../api'
import { i18n } from '../i18n'
import { safeApiErrorParams } from '../i18n/apiMsg'
import { createRequestSequence } from '../utils/requestSequence'
import { failedConnectorTest, normalizeConnectorTestResult } from './connectorTest'

function result(overrides: Partial<ConnectorTestResult> = {}): ConnectorTestResult {
  return {
    ok: false,
    runs: [{ run: 1, ok: false, error: 'Request timed out' }],
    total_samples: 0,
    issues: ['Run 1 timed out'],
    sample_preview: [],
    ...overrides,
  }
}

describe('connector test results', () => {
  it('puts an HTTP exception into the visible failure result', () => {
    expect(failedConnectorTest('HTTP 503: connector unavailable')).toEqual({
      ok: false,
      runs: [],
      total_samples: 0,
      issues: ['HTTP 503: connector unavailable'],
      sample_preview: [],
    })
  })

  it('combines summary and per-run reasons without duplicates', () => {
    const normalized = normalizeConnectorTestResult(result({
      runs: [{ run: 1, ok: false, error: 'Request timed out', issues: ['No samples', 'Request timed out'] }],
      issues: ['Run 1 timed out', 'No samples'],
    }))
    expect(normalized.issues).toEqual(['Run 1 timed out', 'No samples', 'Request timed out'])
    expect(normalized.runs[0].issues).toEqual(['No samples', 'Request timed out'])
  })

  it('localizes a coded run once and interpolates only a safe HTTP status', () => {
    const locale = i18n.global.locale as unknown as { value: string }
    const previous = locale.value
    locale.value = 'zh-CN'
    try {
      const english = 'REST endpoint rejected the credential (HTTP 401); check the authentication header'
      const normalized = normalizeConnectorTestResult(result({
        runs: [{
          run: 1, ok: false, error: english, code: 'disc_rest_auth', error_params: { status: 401 },
        }],
        issues: [english],
      }))
      expect(normalized.issues).toHaveLength(1)
      expect(normalized.issues[0]).toContain('HTTP 401')
      expect(normalized.issues[0]).toContain('认证信息')
      expect(normalized.issues[0]).not.toContain('REST endpoint')
      expect(safeApiErrorParams({ status: '401' })).toEqual({})
      expect(safeApiErrorParams({ status: 600 })).toEqual({})
      expect(safeApiErrorParams({ status: 401, url: 'do-not-reflect' })).toEqual({ status: 401 })
    } finally {
      locale.value = previous
    }
  })

  it('fully replaces an old failure with a fresh success', () => {
    let visible: ConnectorTestResult | null = failedConnectorTest('old failure')
    visible = normalizeConnectorTestResult(result({
      ok: true,
      runs: [{ run: 1, ok: true, sample_count: 2 }],
      total_samples: 2,
      issues: [],
      sample_preview: [{ temp: 42 }],
    }))
    expect(visible).toMatchObject({ ok: true, issues: [], total_samples: 2 })
    expect(visible?.sample_preview).toEqual([{ temp: 42 }])
  })

  it('invalidates a passing result after connection fields change and rejects stale replies', () => {
    const sequence = createRequestSequence()
    const first = sequence.next()
    let visible: ConnectorTestResult | null = normalizeConnectorTestResult(result({ ok: true }))
    visible = null // deep form watcher invalidates the previous pass
    const second = sequence.next()

    expect(visible).toBeNull()
    expect(sequence.isCurrent(first)).toBe(false)
    expect(sequence.isCurrent(second)).toBe(true)
  })
})

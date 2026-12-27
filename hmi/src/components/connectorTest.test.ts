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

  it('localizes a Modbus area failure with only validated coordinates', () => {
    const locale = i18n.global.locale as unknown as { value: string }
    const previous = locale.value
    locale.value = 'zh-CN'
    try {
      const english = 'Modbus area holding_registers@12 read failed; check the function area, start address and device state'
      const normalized = normalizeConnectorTestResult(result({
        runs: [{
          run: 1, ok: false, error: english,
          code: 'disc_modbus_area_read',
          error_params: { area: 'holding_registers', start: 12 },
        }],
        issues: [english],
      }))
      expect(normalized.issues).toHaveLength(1)
      expect(normalized.issues[0]).toContain('holding_registers@12')
      expect(normalized.issues[0]).toContain('读取失败')
      expect(normalized.issues[0]).not.toContain('read failed')
      // whitelist: fixed area enum + range-checked integer address only
      expect(safeApiErrorParams({ area: 'holding_registers', start: 12 }))
        .toEqual({ area: 'holding_registers', start: 12 })
      expect(safeApiErrorParams({ area: 'secret_area', start: 12 })).toEqual({})
      expect(safeApiErrorParams({ area: 'coils', start: 65536 })).toEqual({})
      expect(safeApiErrorParams({ area: 'coils', start: -1 })).toEqual({})
      expect(safeApiErrorParams({ area: 'coils', start: 1.5 })).toEqual({})
      expect(safeApiErrorParams({ area: 'coils', start: '12' })).toEqual({})
      expect(safeApiErrorParams({ area: 'coils' })).toEqual({})
      expect(safeApiErrorParams({ area: 'coils', start: 12, url: 'do-not-reflect' }))
        .toEqual({ area: 'coils', start: 12 })
    } finally {
      locale.value = previous
    }
  })

  it('localizes MQTT failure codes without interpolation', () => {
    const locale = i18n.global.locale as unknown as { value: string }
    const previous = locale.value
    locale.value = 'zh-CN'
    try {
      const cases: Array<[string, string, string]> = [
        ['disc_mqtt_auth', 'MQTT broker rejected the connection', '用户名密码'],
        ['disc_mqtt_timeout', 'MQTT broker connection timed out', '连接超时'],
        ['disc_mqtt_no_data', 'No MQTT message received during the test', '未收到 MQTT 消息'],
        ['disc_modbus_no_data', 'No Modbus data read during the test', '未读到 Modbus 数据'],
      ]
      for (const [code, english, fragment] of cases) {
        const normalized = normalizeConnectorTestResult(result({
          runs: [{ run: 1, ok: false, error: english, code }],
          issues: [english],
        }))
        expect(normalized.issues[0]).toContain(fragment)
        expect(normalized.issues[0]).not.toContain(english)
      }
    } finally {
      locale.value = previous
    }
  })

  it('localizes summary and run diagnostics by issue code with safe params', () => {
    const locale = i18n.global.locale as unknown as { value: string }
    const previous = locale.value
    locale.value = 'zh-CN'
    try {
      const english = 'MQTT broker connection timed out; check the address, port and timeout'
      const noValues = 'Metric temp received no valid values'
      const coverage = 'Run 1 coverage below threshold: 40%/80%'
      const normalized = normalizeConnectorTestResult(result({
        runs: [{
          run: 1, ok: false, error: english, code: 'disc_mqtt_timeout',
          issues: [coverage], issue_codes: ['test_run_coverage'],
          issue_params: [{ run: 1, coverage: '40%', threshold: '80%' }],
        }],
        issues: [english, coverage, noValues],
        issue_codes: ['', 'test_run_coverage', 'test_metric_no_values'],
        issue_params: [{}, { run: 1, coverage: '40%', threshold: '80%' }, { metric: 'temp' }],
      }))
      expect(normalized.issues).toEqual([
        '第 1 次采集覆盖率低于阈值：40%/80%',
        '指标 temp 未收到有效数值',
        'MQTT Broker 连接超时，请检查地址、端口和超时设置',
      ])
      // an uncoded run failure localizes through its own issue_code
      const uncoded = normalizeConnectorTestResult(result({
        runs: [{
          run: 1, ok: false, error: 'Connector raised RuntimeError',
          issue_code: 'test_run_failed', issue_params: { run: 1 },
        }],
        issues: ['Run 1 failed'],
        issue_codes: ['test_run_failed'], issue_params: [{ run: 1 }],
      }))
      expect(uncoded.issues).toEqual(['第 1 次采集失败'])
      expect(uncoded.runs[0].error).toBe('第 1 次采集失败')
      // hostile interpolation values never reach the translation
      expect(safeApiErrorParams({ metric: '<img src=x>', run: 1 })).toEqual({ run: 1 })
      expect(safeApiErrorParams({ coverage: '40%', threshold: '80%' }))
        .toEqual({ coverage: '40%', threshold: '80%' })
      expect(safeApiErrorParams({ coverage: 'javascript:alert(1)' })).toEqual({})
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

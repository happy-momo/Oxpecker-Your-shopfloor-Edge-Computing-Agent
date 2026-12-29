import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { api } from '../api/http'
import { useRuntime, type AlertRec, type AssetCard } from './runtime'
import { ackDialogTargetKey } from '../components/ackDraft'

vi.mock('../api/http', () => ({
  api: { get: vi.fn(), post: vi.fn() },
  connectSSE: vi.fn(() => () => {}),
  setToken: vi.fn(),
  UnauthorizedError: class UnauthorizedError extends Error {},
}))
// the store's bulk actions import from '../api' — mock the same functions it
// actually calls so the tests exercise the real mirror logic, not the endpoint
vi.mock('../api', () => ({
  ackAllAsset: vi.fn(),
  ackAllFleet: vi.fn(),
}))

import { ackAllAsset, ackAllFleet } from '../api'

function card(assetId: string): AssetCard {
  return {
    asset_id: assetId,
    name: assetId,
    kind: 'machine',
    runtime: {
      state: 'unknown',
      trust: 'none',
      coverage: 0,
      overall_level: 'unknown',
      worst_metric_level: 'unknown',
      state_reason: '',
      sample_count: 0,
      window_end: '',
      headline: '',
      latest_values: {},
      latest_levels: {},
      alerts: 0,
    },
  }
}

function alert(assetId: string): AlertRec {
  return {
    asset_id: assetId,
    state: 'offline',
    subject: 'offline',
    reason: 'source unavailable',
    headline: '设备断连',
    window_end: '',
    ts: 1,
    acked: false,
    dedup_key: `${assetId}:offline`,
  }
}

describe('runtime alert loading', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.mocked(api.get).mockReset()
    vi.mocked(api.post).mockReset()
    vi.mocked(ackAllAsset).mockReset()
    vi.mocked(ackAllFleet).mockReset()
  })

  it('marks a partial asset failure instead of presenting a false empty state', async () => {
    const rt = useRuntime()
    rt.overviewCards = [card('pump1'), card('fan1')]
    vi.mocked(api.get)
      .mockResolvedValueOnce([alert('pump1')])
      .mockRejectedValueOnce(new Error('fan1 unavailable'))
      .mockResolvedValueOnce([])  // /api/self/alerts (W2 system ledger)

    await rt.loadAlerts()

    expect(rt.alerts).toEqual([alert('pump1')])
    expect(rt.alertsPartialFailure).toBe(true)
  })

  it('clears the partial-failure state after a complete reload', async () => {
    const rt = useRuntime()
    rt.overviewCards = [card('pump1')]
    rt.alertsPartialFailure = true
    vi.mocked(api.get)
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([])  // /api/self/alerts

    await rt.loadAlerts()

    expect(rt.alerts).toEqual([])
    expect(rt.alertsPartialFailure).toBe(false)
  })

  it('merges _system self-alerts into the same list (W2)', async () => {
    const rt = useRuntime()
    rt.overviewCards = [card('pump1')]
    const selfAlert: AlertRec = {
      ...alert('_system'), state: 'selfcheck', subject: 'self',
      overall_level: 'critical', ts: 5, dedup_key: '_system:scheduler_stall',
    }
    vi.mocked(api.get)
      .mockResolvedValueOnce([alert('pump1')])
      .mockResolvedValueOnce([selfAlert])

    await rt.loadAlerts()

    // newest-first: the self alert (ts=5) sorts ahead of the machine one (ts=1)
    expect(rt.alerts).toEqual([selfAlert, alert('pump1')])
    expect(rt.alertsPartialFailure).toBe(false)
    expect(vi.mocked(api.get).mock.calls.map((c) => c[0])).toContain(
      '/api/self/alerts?include_acked=true')

    // single ack rides the dedicated self route, not the config-asset path
    vi.mocked(api.post).mockResolvedValueOnce({ acked: true })
    await rt.acknowledge('_system', 5, '已重启服务', '值班员')
    expect(api.post).toHaveBeenCalledWith('/api/self/alerts/5/ack',
      { ts: 5, note: '已重启服务', operator: '值班员' })
    expect(selfAlert.acked).toBe(true)
  })

  it('bulk-acks _system through the self ack-all route (W2)', async () => {
    const rt = useRuntime()
    const selfAlert: AlertRec = {
      ...alert('_system'), state: 'selfcheck', subject: 'self', ts: 5,
      dedup_key: '_system:llm_queue',
    }
    rt.overviewCards = []
    rt.alerts = [selfAlert]
    vi.mocked(api.post).mockResolvedValueOnce({ acked: 1 })

    const total = await rt.acknowledgeMany(['_system'], 'self', '', '值班员')

    expect(total).toBe(1)
    expect(api.post).toHaveBeenCalledWith('/api/self/alerts/ack-all',
      { note: '', operator: '值班员' })
    expect(ackAllAsset).not.toHaveBeenCalled()
    expect(selfAlert.acked).toBe(true)
  })
})

describe('acknowledgement draft identity', () => {
  const target = { asset_id: 'pump1', ts: 1 }

  it('does not treat an equivalent recreated asset array as a new target', () => {
    expect(ackDialogTargetKey(null, ['pump1'], false, undefined)).toBe(
      ackDialogTargetKey(null, ['pump1'], false, undefined))
  })

  it('changes identity when the operator switches alert or bulk scope', () => {
    const initial = ackDialogTargetKey(target, undefined, false, undefined)
    expect(ackDialogTargetKey({ ...target, ts: 2 }, undefined, false, undefined))
      .not.toBe(initial)
    expect(ackDialogTargetKey(null, ['fan1'], false, undefined))
      .not.toBe(ackDialogTargetKey(null, ['pump1'], false, undefined))
    expect(ackDialogTargetKey(null, ['pump1'], false, 'warn'))
      .not.toBe(ackDialogTargetKey(null, ['pump1'], false, 'critical'))
  })
})

describe('bulk ack mirrors the store, not just the server ledger', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.mocked(api.get).mockReset()
    vi.mocked(api.post).mockReset()
    vi.mocked(ackAllAsset).mockReset()
    vi.mocked(ackAllFleet).mockReset()
  })

  /** the bug this guards: 全场确认 rewrote the server ledger but rt.alerts
   * never updated — the Alerts table kept showing acknowledged rows (and the
   * severity chips stayed inflated) until a full page refresh. */
  it('acknowledgeFleet marks matching rows acked + updates card badges', async () => {
    const rt = useRuntime()
    const a1 = alert('pump1')
    const a2 = alert('fan1')
    const acked = { ...alert('motor1'), acked: true }
    const filteredOut = { ...alert('pump1'), subject: 'warn', state: 'warn' }
    rt.overviewCards = [card('pump1'), card('fan1')]
    rt.overviewCards[0].runtime.alerts = 1
    rt.overviewCards[1].runtime.alerts = 1
    rt.alerts = [a1, a2, acked, filteredOut]
    vi.mocked(ackAllFleet).mockResolvedValueOnce({ acked: 3 })

    // subject filter — only the offline-subject rows should flip
    const total = await rt.acknowledgeFleet('offline', '', '值班员')

    expect(total).toBe(3)
    expect(ackAllFleet).toHaveBeenCalledWith('', 'offline', '值班员')
    expect(a1.acked).toBe(true)
    expect(a2.acked).toBe(true)
    expect(acked.acked).toBe(true)          // already acked — untouched
    expect(filteredOut.acked).toBe(false)   // subject mismatch — untouched
    expect(rt.unackedAlerts).toHaveLength(1)
    // per-asset badge recomputed from the mirrored rows
    expect(rt.overviewCards[0].runtime.alerts).toBe(1)  // the warn row survived
    expect(rt.overviewCards[1].runtime.alerts).toBe(0)
  })

  it('acknowledgeMany sweeps only the given assets and mirrors them', async () => {
    const rt = useRuntime()
    const a1 = alert('pump1')
    const a2 = alert('fan1')
    rt.overviewCards = [card('pump1'), card('fan1')]
    rt.alerts = [a1, a2]
    vi.mocked(ackAllAsset).mockResolvedValue({ acked: 1 })

    const total = await rt.acknowledgeMany(['pump1'], null, '已处理', '值班员')

    expect(total).toBe(1)
    expect(ackAllAsset).toHaveBeenCalledTimes(1)
    expect(ackAllAsset).toHaveBeenCalledWith('pump1', null, '已处理', '值班员')
    expect(a1.acked).toBe(true)
    expect((a1 as any).ack_note).toBe('已处理')
    expect(a1.acked_at).toEqual(expect.any(Number))
    expect(a2.acked).toBe(false)
    expect(rt.unackedAlerts).toHaveLength(1)
  })

  it('passes the operator signature through and mirrors ack_by (v0.11)', async () => {
    const rt = useRuntime()
    const a1 = alert('pump1')
    rt.overviewCards = [card('pump1')]
    rt.alerts = [a1]
    vi.mocked(ackAllAsset).mockResolvedValue({ acked: 1 })

    await rt.acknowledgeMany(['pump1'], null, '已处理', '张三')

    expect(ackAllAsset).toHaveBeenCalledWith('pump1', null, '已处理', '张三')
    expect(a1.ack_by).toBe('张三')

    // single ack: operator lands in the POST body AND the mirrored row
    vi.mocked(api.post).mockResolvedValueOnce({ acked: true })
    const a2 = { ...alert('pump1'), ts: 2 }
    rt.alerts.push(a2)
    await rt.acknowledge('pump1', 2, '更换联轴器', '李四')
    expect(api.post).toHaveBeenCalledWith('/api/assets/pump1/alerts/2/ack',
      { ts: 2, note: '更换联轴器', operator: '李四' })
    expect(a2.ack_by).toBe('李四')

    // feedback carries the signature too
    vi.mocked(api.post).mockResolvedValueOnce({ recorded: true })
    await rt.sendFeedback('pump1', '阈值偏保守', '王五')
    expect(api.post).toHaveBeenCalledWith('/api/assets/pump1/feedback',
      { note: '阈值偏保守', operator: '王五' })
  })
})

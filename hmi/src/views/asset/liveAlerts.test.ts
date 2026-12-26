import { describe, expect, it } from 'vitest'
import {
  canAcknowledgeAll, canFoldAlerts, shouldRefreshAlertsForSnapshot, visibleAlerts,
} from './liveAlerts'

describe('live alert actions', () => {
  it('offers device-wide acknowledgement for two and three active alerts', () => {
    expect(canAcknowledgeAll(0)).toBe(false)
    expect(canAcknowledgeAll(1)).toBe(false)
    expect(canAcknowledgeAll(2)).toBe(true)
    expect(canAcknowledgeAll(3)).toBe(true)
  })

  it('keeps list folding independent from acknowledgement', () => {
    expect(canFoldAlerts(2)).toBe(false)
    expect(canFoldAlerts(3)).toBe(false)
    expect(canFoldAlerts(4)).toBe(true)
    expect(canAcknowledgeAll(4)).toBe(true)
  })

  it('folds only the display rows while bulk scope remains the full array', () => {
    const alerts = ['warn', 'critical', 'offline', 'stale']
    expect(visibleAlerts(alerts, false)).toEqual(['warn', 'critical', 'offline'])
    expect(visibleAlerts(alerts, true)).toEqual(alerts)
  })

  it('refreshes active rows for each new same-asset snapshot window', () => {
    expect(shouldRefreshAlertsForSnapshot('pump1', 'pump1', '2026-12-25T19:10:54Z', ''))
      .toBe(true)
    expect(shouldRefreshAlertsForSnapshot(
      'pump1', 'pump1', '2026-12-25T19:10:54Z', '2026-12-25T19:10:54Z',
    )).toBe(false)
    expect(shouldRefreshAlertsForSnapshot(
      'pump1', 'pump1', '2026-12-25T19:11:04Z', '2026-12-25T19:10:54Z',
    )).toBe(true)
  })

  it('does not refresh from another asset or a windowless overview backfill', () => {
    expect(shouldRefreshAlertsForSnapshot('fan1', 'pump1', '2026-12-25T19:10:54Z', ''))
      .toBe(false)
    expect(shouldRefreshAlertsForSnapshot('pump1', 'pump1', undefined, '')).toBe(false)
  })
})

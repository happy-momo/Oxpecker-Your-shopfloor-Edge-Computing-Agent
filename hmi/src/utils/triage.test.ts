import { describe, expect, it } from 'vitest'
import type { TriageCandidate, TriageChronic, TriageDrift } from '../api'
import {
  candidateBandEdges, driftChip, driftsForCandidates, intervalTrendKey, recurrenceFor,
  recoveryFor, triageLevelLabelKey, triageSubjectColor, triageSubjectKey,
  triageSubjectLabelKey,
} from './triage'

function candidate(over: Partial<TriageCandidate> = {}): TriageCandidate {
  return {
    metric: 'temp', unit: 'degC', level: 'warn',
    mean: 70, max: 71, min: 68,
    band: { warn_max: 68, crit_max: 73 },
    trend_word: '', evidence: { window_end: '2026-12-29T12:00:00Z' },
    ...over,
  }
}

function chronic(over: Partial<TriageChronic> = {}): TriageChronic {
  return {
    window_count: 5, span_days: 4,
    recurrences: [], drifts: [], recoveries: [],
    ...over,
  }
}

describe('triageSubjectKey / color / label', () => {
  it('maps crit → critical and keeps known subjects', () => {
    expect(triageSubjectKey('crit')).toBe('critical')
    expect(triageSubjectKey('warn')).toBe('warn')
    expect(triageSubjectKey('offline')).toBe('offline')
  })
  it('falls back to unknown for unrecognized subjects', () => {
    expect(triageSubjectKey('bogus')).toBe('unknown')
    expect(triageSubjectKey('')).toBe('unknown')
  })
  it('returns a color and label key for every subject', () => {
    expect(triageSubjectColor('critical')).toMatch(/^#/)
    expect(triageSubjectLabelKey('warn')).toBe('meta.state.warn')
    expect(triageSubjectLabelKey('crit')).toBe('meta.state.critical')
  })
})

describe('triageLevelLabelKey', () => {
  it('maps metric levels onto level label keys', () => {
    expect(triageLevelLabelKey('critical')).toBe('meta.level.crit')
    expect(triageLevelLabelKey('crit')).toBe('meta.level.crit')
    expect(triageLevelLabelKey('warn')).toBe('meta.level.warn')
    expect(triageLevelLabelKey('info')).toBe('meta.level.info')
    expect(triageLevelLabelKey('whatever')).toBe('meta.level.info')
  })
})

describe('candidateBandEdges', () => {
  it('cites the crossed high-side warn edge', () => {
    const edges = candidateBandEdges(candidate())
    expect(edges).toEqual([{ key: 'warn_max', value: 68 }])
  })
  it('adds the crit edge for a critical high-side crossing', () => {
    const edges = candidateBandEdges(candidate({ level: 'critical', max: 75 }))
    expect(edges).toEqual([
      { key: 'warn_max', value: 68 },
      { key: 'crit_max', value: 73 },
    ])
  })
  it('cites low-side edges when the value fell below warn_min', () => {
    const edges = candidateBandEdges(candidate({
      level: 'critical', mean: 2, max: 3, min: 1,
      band: { warn_min: 5, crit_min: 3 },
    }))
    expect(edges).toEqual([
      { key: 'warn_min', value: 5 },
      { key: 'crit_min', value: 3 },
    ])
  })
  it('returns nothing when no edge was crossed', () => {
    expect(candidateBandEdges(candidate({ max: 60, mean: 59, min: 58 }))).toEqual([])
  })
})

describe('intervalTrendKey', () => {
  it('maps the three material trends and hides unknown', () => {
    expect(intervalTrendKey('shortening')).toBe('triage.intervalShortening')
    expect(intervalTrendKey('lengthening')).toBe('triage.intervalLengthening')
    expect(intervalTrendKey('steady')).toBe('triage.intervalSteady')
    expect(intervalTrendKey('unknown')).toBeNull()
  })
})

describe('recurrenceFor / recoveryFor', () => {
  const c = chronic({
    recurrences: [
      { subject: 'warn', count_7d: 4, count_total: 6, last_ts: 100, interval_trend: 'shortening' },
      { subject: 'offline', count_7d: 1, count_total: 1, last_ts: 90, interval_trend: 'unknown' },
    ],
    recoveries: [
      { subject: 'warn', alert_ts: 100, recovered: true, recovery_windows: 2, recovery_s: 120 },
    ],
  })
  it('finds the row for the card subject', () => {
    expect(recurrenceFor(c, 'warn')?.count_7d).toBe(4)
    expect(recoveryFor(c, 'warn')?.recovered).toBe(true)
  })
  it('returns null for a subject with no history or empty inputs', () => {
    expect(recurrenceFor(c, 'stale')).toBeNull()
    expect(recurrenceFor(null, 'warn')).toBeNull()
    expect(recoveryFor(c, '')).toBeNull()
  })
})

describe('driftsForCandidates', () => {
  const c = chronic({
    drifts: [
      { metric: 'temp', unit: 'degC', direction: 'rising', windows: 5, first: 50, last: 62, change: 12, r2: 0.99, span_days: 4 },
      { metric: 'vib', unit: 'mm/s', direction: 'rising', windows: 5, first: 2, last: 3, change: 1, r2: 0.9, span_days: 4 },
    ],
  })
  it('keeps only drifts concerning a candidate metric', () => {
    const out = driftsForCandidates(c, [candidate()])
    expect(out.map((d) => d.metric)).toEqual(['temp'])
  })
  it('handles null chronic and data-link candidates', () => {
    expect(driftsForCandidates(null, [candidate()])).toEqual([])
    expect(driftsForCandidates(c, [candidate({ metric: null })])).toEqual([])
  })
})

describe('driftChip', () => {
  function drift(over: Partial<TriageDrift> = {}): TriageDrift {
    return {
      metric: 'temp', unit: 'degC', direction: 'rising', windows: 5,
      first: 50, last: 62, change: 12, r2: 0.99, span_days: 4,
      ...over,
    }
  }
  it('multi-day spans keep the days wording', () => {
    expect(driftChip(drift())).toEqual({
      key: 'triage.driftRising',
      params: { metric: 'temp', first: 50, last: 62, days: 4 },
    })
    expect(driftChip(drift({ direction: 'falling', span_days: 1 })).key)
      .toBe('triage.driftFalling')
  })
  it('sub-day spans switch to hours — never claim days the data lacks', () => {
    expect(driftChip(drift({ span_days: 0.25 }))).toEqual({
      key: 'triage.driftRisingHours',
      params: { metric: 'temp', first: 50, last: 62, hours: 6 },
    })
    expect(driftChip(drift({ direction: 'falling', span_days: 0.5 })).key)
      .toBe('triage.driftFallingHours')
  })
  it('tiny spans floor at 1 hour instead of showing 0', () => {
    const chip = driftChip(drift({ span_days: 0.01 }))
    expect(chip.params.hours).toBe(1)
  })
})
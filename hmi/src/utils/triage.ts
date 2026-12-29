// Triage card presentation helpers — pure functions, unit-tested.
// The backend owns every fact; this module only maps machine vocabulary onto
// i18n keys / colors and picks which band edges a candidate row should cite.
import { stateMeta, type AssetState } from '../theme/meta'
import type { TriageCandidate, TriageChronic, TriageDrift, TriageRecurrence } from '../api'

/** alert subject / metric level → stateMeta key ('crit' → 'critical'). */
export function triageSubjectKey(subject: string): string {
  const s = subject === 'crit' ? 'critical' : subject
  return s in stateMeta ? s : 'unknown'
}

export function triageSubjectColor(subject: string): string {
  return stateMeta[triageSubjectKey(subject) as AssetState].color
}

/** i18n label key for an alert subject (warn/critical/offline/stale). */
export function triageSubjectLabelKey(subject: string): string {
  return stateMeta[triageSubjectKey(subject) as AssetState].labelKey
}

/** i18n label key for a metric level (info/warn/critical). */
export function triageLevelLabelKey(level: string): string {
  if (level === 'critical' || level === 'crit') return 'meta.level.crit'
  if (level === 'warn') return 'meta.level.warn'
  return 'meta.level.info'
}

/**
 * The band edges worth citing for one candidate: the edge the value actually
 * crossed, on the side it crossed. A high-side crossing cites warn_max (and
 * crit_max when critical); a low-side crossing cites the *_min edges.
 */
export function candidateBandEdges(c: TriageCandidate): Array<{ key: string; value: number }> {
  const out: Array<{ key: string; value: number }> = []
  const v = typeof c.max === 'number' ? c.max : c.mean
  const lo = typeof c.min === 'number' ? c.min : c.mean
  const push = (key: string, val: unknown) => {
    if (typeof val === 'number' && Number.isFinite(val)) out.push({ key, value: val })
  }
  if (typeof v === 'number' && typeof c.band.warn_max === 'number' && v > c.band.warn_max) {
    push('warn_max', c.band.warn_max)
    if (c.level === 'critical') push('crit_max', c.band.crit_max)
  }
  if (typeof lo === 'number' && typeof c.band.warn_min === 'number' && lo < c.band.warn_min) {
    push('warn_min', c.band.warn_min)
    if (c.level === 'critical') push('crit_min', c.band.crit_min)
  }
  return out
}

/** i18n key for the interval-trend word (unknown → no chip at all). */
export function intervalTrendKey(trend: TriageRecurrence['interval_trend']): string | null {
  if (trend === 'shortening') return 'triage.intervalShortening'
  if (trend === 'lengthening') return 'triage.intervalLengthening'
  if (trend === 'steady') return 'triage.intervalSteady'
  return null
}

/** The recurrence row for the card's own subject, if the ledger has one. */
export function recurrenceFor(chronic: TriageChronic | null, subject: string): TriageRecurrence | null {
  if (!chronic || !subject) return null
  return chronic.recurrences.find((r) => r.subject === subject) ?? null
}

/** The newest recovery episode for the card's subject (data self-evidence). */
export function recoveryFor(chronic: TriageChronic | null, subject: string) {
  if (!chronic || !subject) return null
  return chronic.recoveries.find((r) => r.subject === subject) ?? null
}

/** Drifts that concern one of the card's candidate metrics. */
export function driftsForCandidates(chronic: TriageChronic | null, candidates: TriageCandidate[]) {
  if (!chronic) return []
  const keys = new Set(candidates.map((c) => c.metric).filter(Boolean))
  return chronic.drifts.filter((d) => keys.has(d.metric))
}

/**
 * The drift chip's i18n key + params. A span under one day reads in HOURS —
 * "多日上升（0.02 天）" would claim days the data does not cover (the backend
 * now retrieves by time span, but dense cadences still produce sub-day drifts).
 */
export function driftChip(d: TriageDrift): { key: string; params: Record<string, string | number> } {
  const dir = d.direction === 'rising' ? 'Rising' : 'Falling'
  const base = { metric: d.metric, first: d.first, last: d.last }
  if (d.span_days < 1) {
    return { key: `triage.drift${dir}Hours`, params: { ...base, hours: Math.max(1, Math.round(d.span_days * 24)) } }
  }
  return { key: `triage.drift${dir}`, params: { ...base, days: d.span_days } }
}
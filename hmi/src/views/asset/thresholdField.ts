export type ParsedThresholdField =
  | { kind: 'empty' }
  | { kind: 'ok'; v: number }
  | { kind: 'bad' }

export const THRESHOLD_FIELDS = [
  'norm_min', 'norm_max', 'warn_min', 'warn_max', 'crit_min', 'crit_max',
] as const
export type ThresholdFieldName = typeof THRESHOLD_FIELDS[number]
export type ThresholdForm = Record<ThresholdFieldName, string>

export function calibrationForm(
  candidate: Partial<ThresholdBandBounds>,
): ThresholdForm | null {
  const form = {} as ThresholdForm
  for (const field of THRESHOLD_FIELDS) {
    const value = candidate[field]
    if (value == null) form[field] = ''
    else if (typeof value === 'number' && Number.isFinite(value)) form[field] = String(value)
    else return null
  }
  return form
}

/** Vue number inputs can supply numbers even when the form is typed as strings. */
export function isCollectOnly(
  metric: Partial<Record<'warn_min' | 'warn_max' | 'crit_min' | 'crit_max', string | number>>,
): boolean {
  return (['warn_min', 'warn_max', 'crit_min', 'crit_max'] as const)
    .every((field) => parseThresholdField(metric[field]).kind === 'empty')
}

export interface ThresholdBandBounds {
  norm_min?: number | null
  norm_max?: number | null
  warn_min?: number | null
  warn_max?: number | null
  crit_min?: number | null
  crit_max?: number | null
}

/** Match the server's shared guard: reject inverted escalation boundaries, not all interval intersections. */
export function findThresholdBandInversion(
  bands: ThresholdBandBounds,
): 'warn' | 'normal' | null {
  const critLo = bands.crit_min ?? null
  const critHi = bands.crit_max ?? null

  for (const [loKey, hiKey, name] of [
    ['warn_min', 'warn_max', 'warn'],
    ['norm_min', 'norm_max', 'normal'],
  ] as const) {
    const refLo = bands[loKey] ?? null
    const refHi = bands[hiKey] ?? null
    if (refLo === null && refHi === null) continue

    if (critHi !== null && refHi !== null && critHi < refHi) {
      const critEntirelyBelow = (refLo !== null && critHi <= refLo)
        || (refLo === null && critLo !== null)
      if (!critEntirelyBelow) return name
    }

    if (critLo !== null) {
      if (refLo !== null && critLo <= refLo) continue
      if (refLo === null && refHi !== null) continue
      if (refHi !== null && critLo >= refHi) continue
      if (refHi === null && critHi !== null) continue
      return name
    }
  }
  return null
}

/** Vue number inputs can supply a number even when the form is typed as strings. */
export function parseThresholdField(
  raw: string | number | null | undefined,
): ParsedThresholdField {
  const s = String(raw ?? '').trim()
  if (!s) return { kind: 'empty' }
  const v = Number(s)
  if (!Number.isFinite(v)) return { kind: 'bad' }
  return { kind: 'ok', v }
}

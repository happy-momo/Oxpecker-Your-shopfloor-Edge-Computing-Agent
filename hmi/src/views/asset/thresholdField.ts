export type ParsedThresholdField =
  | { kind: 'empty' }
  | { kind: 'ok'; v: number }
  | { kind: 'bad' }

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

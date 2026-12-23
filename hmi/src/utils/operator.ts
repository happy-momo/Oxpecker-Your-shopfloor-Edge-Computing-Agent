// Operator signature — shift-crew attribution for ack/feedback on the shared
// PIN terminal (audit enrichment, NOT authentication). The name is remembered
// in localStorage so one entry lasts a whole shift; a handover edits it once.
// Defensive like i18n/index.ts: every storage access is guarded (SSR/tests).
const STORAGE_KEY = 'oxpecker.operator'
const MAX_LEN = 64

/** strip control chars + bound, mirroring the backend's clean_operator */
export function cleanOperator(name: string): string {
  return Array.from(name).filter((ch) => ch >= ' ' && ch !== '\x7f').join('').trim().slice(0, MAX_LEN)
}

export function loadOperator(): string {
  try {
    return cleanOperator(localStorage.getItem(STORAGE_KEY) || '')
  } catch {
    return ''
  }
}

export function saveOperator(name: string): string {
  const clean = cleanOperator(name)
  try {
    localStorage.setItem(STORAGE_KEY, clean)
  } catch { /* private mode / disabled storage — the signature still submits */ }
  return clean
}

export const OPERATOR_MAX = MAX_LEN
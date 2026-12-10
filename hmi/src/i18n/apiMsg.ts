// Localize backend errors by machine code, fall back to the English text.
//
// The backend envelope carries an optional `code` (oxpecker/errors.py); the
// zh locale translates known codes under `errors.<code>`. Unknown codes and
// arbitrary provider exception strings have no translation — showing the
// English original is the correct degradation.
import { i18n } from './index'

export function apiMsg(e: unknown): string {
  const code = (e as { code?: string })?.code
  if (code && i18n.global.te(`errors.${code}`)) {
    return i18n.global.t(`errors.${code}`)
  }
  return e instanceof Error ? e.message : String(e)
}

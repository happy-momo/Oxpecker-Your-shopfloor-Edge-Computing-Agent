// Localize backend errors by machine code, fall back to the English text.
//
// The backend envelope carries an optional `code` (oxpecker/errors.py); the
// zh locale translates known codes under `errors.<code>`. Unknown codes and
// arbitrary provider exception strings have no translation — showing the
// English original is the correct degradation. Only a validated HTTP status
// is accepted as interpolation data; never forward an arbitrary error object.
import { i18n } from './index'

export interface ApiErrorParams extends Record<string, unknown> {
  status?: number
}

export function safeApiErrorParams(value: unknown): ApiErrorParams {
  if (!value || typeof value !== 'object') return {}
  const status = (value as { status?: unknown }).status
  return typeof status === 'number' && Number.isInteger(status) && status >= 100 && status <= 599
    ? { status } : {}
}

export function apiMsg(e: unknown, params: ApiErrorParams = {}): string {
  const code = (e as { code?: string })?.code
  if (code && i18n.global.te(`errors.${code}`)) {
    return i18n.global.t(`errors.${code}`, safeApiErrorParams(params))
  }
  return e instanceof Error ? e.message : String(e)
}

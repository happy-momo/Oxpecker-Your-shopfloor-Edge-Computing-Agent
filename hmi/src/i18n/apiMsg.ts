// Localize backend errors by machine code, fall back to the English text.
//
// The backend envelope carries an optional `code` (oxpecker/errors.py); the
// zh locale translates known codes under `errors.<code>`. Unknown codes and
// arbitrary provider exception strings have no translation — showing the
// English original is the correct degradation. Only validated interpolation
// values are accepted (HTTP status; Modbus scan area coordinates; connector
// test diagnostics — operator input or computed percentages, not provider
// data); never forward an arbitrary error object.
import { i18n } from './index'

export interface ApiErrorParams extends Record<string, unknown> {
  status?: number
  area?: string
  start?: number
  metric?: string
  run?: number
  coverage?: string
  threshold?: string
  count?: number
  required?: number
  age_s?: number
}

const MODBUS_AREAS = new Set(['holding_registers', 'input_registers', 'coils', 'discrete_inputs'])
// metric keys are validated server-side (cfg_metric_key_invalid); mirror the
// shape so a hostile payload can never inject markup through interpolation
const METRIC_KEY = /^[A-Za-z0-9_-]{1,32}$/
// computed percentage strings like "67%" / "100%"
const PERCENT = /^\d{1,3}%$/

export function safeApiErrorParams(value: unknown): ApiErrorParams {
  if (!value || typeof value !== 'object') return {}
  const out: ApiErrorParams = {}
  const v = value as Record<string, unknown>
  const status = v.status
  if (typeof status === 'number' && Number.isInteger(status) && status >= 100 && status <= 599) {
    out.status = status
  }
  const area = v.area
  const start = v.start
  if (typeof area === 'string' && MODBUS_AREAS.has(area)
    && typeof start === 'number' && Number.isInteger(start) && start >= 0 && start <= 65535) {
    out.area = area
    out.start = start
  }
  if (typeof v.metric === 'string' && METRIC_KEY.test(v.metric)) out.metric = v.metric
  if (typeof v.run === 'number' && Number.isInteger(v.run) && v.run >= 1 && v.run <= 10) out.run = v.run
  if (typeof v.coverage === 'string' && PERCENT.test(v.coverage)) out.coverage = v.coverage
  if (typeof v.threshold === 'string' && PERCENT.test(v.threshold)) out.threshold = v.threshold
  if (typeof v.count === 'number' && Number.isInteger(v.count) && v.count >= 0 && v.count <= 100000) out.count = v.count
  if (typeof v.required === 'number' && Number.isInteger(v.required) && v.required >= 1 && v.required <= 100000) out.required = v.required
  if (typeof v.age_s === 'number' && Number.isInteger(v.age_s) && v.age_s >= 0 && v.age_s <= 100000000) out.age_s = v.age_s
  return out
}

export function apiMsg(e: unknown, params: ApiErrorParams = {}): string {
  const code = (e as { code?: string })?.code
  if (code && i18n.global.te(`errors.${code}`)) {
    return i18n.global.t(`errors.${code}`, safeApiErrorParams(params))
  }
  return e instanceof Error ? e.message : String(e)
}

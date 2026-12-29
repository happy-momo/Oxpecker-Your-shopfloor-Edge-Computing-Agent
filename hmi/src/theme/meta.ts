// State / trust / level metadata — the single source of truth for the UI's
// state colors and i18n label keys (spec §1.1 mapping table).
//
// WHY HEX LITERALS LIVE HERE: TS cannot read CSS custom properties, and
// SVG/canvas consumers (ECharts theme, sparklines, spectrum strip) need real
// color strings. Every hex below is copied verbatim from src/theme/tokens.css
// (same-source contract) — when a token changes, change it here too.
//
// Backend contract (oxpecker/oxpecker/config/model.py) spells trust
// full|partial|low|none and has no 'warn' AssetState; the vocabulary below is
// the design-system spelling agreed in the spec, so callers map backend values
// onto these keys before rendering.
export type AssetState =
  | 'healthy'
  | 'warn'
  | 'critical'
  | 'insufficient'
  | 'unknown'
  | 'offline'
  | 'stale'
  | 'planned_downtime'
  | 'partial'
export type TrustLevel = 'high' | 'medium' | 'low'
export type AlertLevel = 'ok' | 'warn' | 'crit'

// `labelKey` (i18n key under meta.*) is authoritative. Consumers must use
// stateLabel()/levelLabel()/trustLabel() below — the legacy Chinese `label`
// fields were removed at the end of the i18n migration so any missed
// consumer surfaces as a TS error.
export const stateMeta: Record<AssetState, { color: string; labelKey: string; glow?: boolean }> = {
  healthy:          { color: '#3DDC97', labelKey: 'meta.state.healthy' },
  warn:             { color: '#F5B84C', labelKey: 'meta.state.warn' },
  critical:         { color: '#FF6B5E', labelKey: 'meta.state.critical', glow: true }, // 唯一允许光晕的状态
  offline:          { color: '#FF6B5E', labelKey: 'meta.state.offline' }, // 数据故障按 crit 处理
  stale:            { color: '#7E93AC', labelKey: 'meta.state.stale' },
  planned_downtime: { color: '#273043', labelKey: 'meta.state.planned_downtime' }, // 不计告警
  insufficient:     { color: '#273043', labelKey: 'meta.state.insufficient' },
  unknown:          { color: '#273043', labelKey: 'meta.state.unknown' },
  // backend PARTIAL: data present but coverage below threshold — same dim
  // tone as insufficient (it IS the insufficient family), never a fault color
  partial:          { color: '#273043', labelKey: 'meta.state.insufficient' },
}

export const levelMeta: Record<AlertLevel, { color: string; labelKey: string }> = {
  ok:   { color: '#3DDC97', labelKey: 'meta.level.info' },
  warn: { color: '#F5B84C', labelKey: 'meta.level.warn' },
  crit: { color: '#FF6B5E', labelKey: 'meta.level.crit' },
}

// Agent self-alert subject (W2). Deliberately NOT an AssetState: machines
// never enter this state — it colors the reserved _system alert rows with
// the fact-cyan so agent trouble reads distinct from machine faults.
export const selfMeta = { color: '#46E2DB', labelKey: 'meta.self' } as const

export const trustMeta: Record<TrustLevel, { color: string; labelKey: string }> = {
  high:   { color: '#46E2DB', labelKey: 'meta.trust.trusted' }, // trust 一律用青色（事实可信度）
  medium: { color: '#F5B84C', labelKey: 'meta.trust.partial' },
  low:    { color: '#FF6B5E', labelKey: 'meta.trust.none' },
}

// Locale-aware label helpers — the ONLY supported way to render state/level/
// trust labels from components (i18n-reactive).
import { i18n } from '../i18n'
export const stateLabel = (s: AssetState): string => i18n.global.t(stateMeta[s].labelKey)
export const levelLabel = (l: AlertLevel): string => i18n.global.t(levelMeta[l].labelKey)
export const trustLabel = (t: TrustLevel): string => i18n.global.t(trustMeta[t].labelKey)

/**
 * Threshold-band spec for ONE metric — the chart/band consumers' view of the
 * backend MetricSpec (server/schemas.py `metric_to_dict`, mirrored by the
 * runtime store's MetricSpec). Bands are one-sided on purpose: a value may only
 * have warn_max (pump1 temp 警告>68), so every field is optional and nullable.
 * Consumed by MetricChart (markArea bands + dashed threshold lines) and
 * MetricBand (horizontal threshold strip).
 */
export interface MetricSpecMeta {
  key: string
  unit?: string
  description?: string
  norm_min?: number | null
  norm_max?: number | null
  warn_min?: number | null
  warn_max?: number | null
  crit_min?: number | null
  crit_max?: number | null
}

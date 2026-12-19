// Condition-sentence rendering — localized at the presentation layer.
//
// CONTRACT: the regexes below match the deterministic English headlines
// emitted by oxpecker/analytics/engine.py (state_reason / headline). If you
// change the engine's wording, update these patterns in the same commit —
// an unmatched pattern falls through to the raw English text (safe degrade).
import { i18n } from './i18n'

export function localizeConditionText(value: string | null | undefined): string {
  if (!value) return ''

  const t = i18n.global.t

  const offline = value.match(/^(.+): no data in window — status unknown\.?$/i)
  if (offline) return t('conditions.windowNoData', { asset: offline[1] })

  const critical = value.match(/^(.+): one or more parameters exceed critical bands\.?$/i)
  if (critical) return t('conditions.critical', { asset: critical[1] })

  const warning = value.match(/^(.+): some parameters approach warning bands\.?$/i)
  if (warning) return t('conditions.warning', { asset: warning[1] })

  const nominal = value.match(/^(.+): nominal conditions\.?$/i)
  if (nominal) return t('conditions.nominalLong', { asset: nominal[1] })

  if (value === 'no samples in window') return t('conditions.noSamples')
  if (value === 'no samples for metric') return t('conditions.noSamplesMetric')

  // gate reason codes (analytics/gates.py GateResult.reason) — without these
  // the raw snake_case key leaked into the asset header (live-journey finding)
  if (value === 'no_snapshot') return t('conditions.noSnapshot')
  if (value === 'empty_window_end') return t('conditions.emptyWindowEnd')
  if (value === 'low_coverage') return t('conditions.lowCoverage')

  const insufficient = value.match(/^n=(\d+)<min_samples=(\d+)$/)
  if (insufficient) return t('conditions.insufficient', { n: insufficient[1], need: insufficient[2] })

  if (/^vibration\s+/i.test(value)) {
    return t('conditions.vibrationDemo') + ' — ' + value.replace(/^vibration\s+/i, '')
  }

  return value
}

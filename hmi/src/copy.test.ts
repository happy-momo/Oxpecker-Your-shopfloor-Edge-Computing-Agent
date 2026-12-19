// Presentation-layer localization of engine headlines AND gate reason codes.
// Live-journey regression: the raw snake_case key `no_snapshot` leaked into
// the asset header in both locales — gate codes must map, not fall through.
import { describe, expect, it } from 'vitest'
import { localizeConditionText } from './copy'
import { i18n } from './i18n'

describe('localizeConditionText', () => {
  it('maps gate reason codes instead of leaking raw keys', () => {
    for (const code of ['no_snapshot', 'empty_window_end', 'low_coverage']) {
      const out = localizeConditionText(code)
      expect(out).not.toBe(code)
      expect(out.length).toBeGreaterThan(0)
    }
  })

  it('localizes gate codes in both locales', () => {
    const locale = i18n.global.locale as unknown as { value: string }
    const prev = locale.value
    try {
      locale.value = 'zh-CN'
      expect(localizeConditionText('no_snapshot')).toContain('快照')
      locale.value = 'en-US'
      expect(localizeConditionText('no_snapshot')).toContain('snapshot')
    } finally {
      locale.value = prev
    }
  })

  it('still translates deterministic engine headlines', () => {
    expect(localizeConditionText('Pump 1: nominal conditions.')).not.toBe(
      'Pump 1: nominal conditions.')
    expect(localizeConditionText('')).toBe('')
    expect(localizeConditionText(null)).toBe('')
  })

  it('falls through safely on unmatched text', () => {
    expect(localizeConditionText('free-form operator note')).toBe(
      'free-form operator note')
  })
})
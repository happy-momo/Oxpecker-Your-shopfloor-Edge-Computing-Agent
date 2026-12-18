import { describe, expect, it } from 'vitest'
import { parseThresholdField } from './thresholdField'

describe('threshold field parsing', () => {
  it('accepts numbers supplied by a number input at runtime', () => {
    expect(parseThresholdField(0)).toEqual({ kind: 'ok', v: 0 })
    expect(parseThresholdField(12.5)).toEqual({ kind: 'ok', v: 12.5 })
  })

  it('trims string input and preserves empty-as-unchanged semantics', () => {
    expect(parseThresholdField(' -3.5 ')).toEqual({ kind: 'ok', v: -3.5 })
    expect(parseThresholdField('')).toEqual({ kind: 'empty' })
    expect(parseThresholdField('   ')).toEqual({ kind: 'empty' })
    expect(parseThresholdField(null)).toEqual({ kind: 'empty' })
    expect(parseThresholdField(undefined)).toEqual({ kind: 'empty' })
  })

  it('rejects values that are not finite numbers', () => {
    expect(parseThresholdField('not-a-number')).toEqual({ kind: 'bad' })
    expect(parseThresholdField(Number.NaN)).toEqual({ kind: 'bad' })
    expect(parseThresholdField(Number.POSITIVE_INFINITY)).toEqual({ kind: 'bad' })
  })
})

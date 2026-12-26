import { describe, expect, it } from 'vitest'
import { calibrationForm, findThresholdBandInversion, isCollectOnly, parseThresholdField } from './thresholdField'

describe('threshold band escalation validation', () => {
  it('allows a critical band that contains the warning band', () => {
    expect(findThresholdBandInversion({
      warn_min: 60, warn_max: 68, crit_min: 55, crit_max: 70,
    })).toBeNull()
  })

  it('rejects a critical boundary that falls inside the warning band', () => {
    expect(findThresholdBandInversion({
      warn_min: 60, warn_max: 68, crit_min: 55, crit_max: 65,
    })).toBe('warn')
  })

  it('allows a low-side critical band below the normal range', () => {
    expect(findThresholdBandInversion({
      norm_min: 40, norm_max: 65,
      warn_min: 60, crit_min: 10, crit_max: 30,
    })).toBeNull()
  })

  it('checks critical boundaries against the normal range too', () => {
    expect(findThresholdBandInversion({
      norm_min: 40, norm_max: 65, crit_min: 45, crit_max: 70,
    })).toBe('normal')
  })
})

describe('complete calibration candidates', () => {
  it('overwrites every editor field and clears explicitly absent bounds', () => {
    expect(calibrationForm({
      norm_min: 0.2965, norm_max: 0.3105,
      warn_min: 0.2354, warn_max: 0.3576,
      crit_min: null, crit_max: 0.4013,
    })).toEqual({
      norm_min: '0.2965', norm_max: '0.3105',
      warn_min: '0.2354', warn_max: '0.3576',
      crit_min: '', crit_max: '0.4013',
    })
  })

  it('does not invent a normal bound missing from the candidate', () => {
    expect(calibrationForm({ warn_max: 70, crit_max: 75 })).toEqual({
      norm_min: '', norm_max: '', warn_min: '', warn_max: '70', crit_min: '', crit_max: '75',
    })
    expect(calibrationForm({ norm_max: Number.NaN })).toBeNull()
  })
})

describe('collect-only metric state', () => {
  it('accepts numbers supplied by Vue number inputs without throwing', () => {
    expect(isCollectOnly({ warn_min: '', warn_max: 1000.1, crit_min: '', crit_max: 1000.2 })).toBe(false)
    expect(isCollectOnly({ warn_min: '', warn_max: '', crit_min: '', crit_max: '' })).toBe(true)
  })
})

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

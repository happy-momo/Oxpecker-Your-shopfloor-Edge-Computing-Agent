import { describe, expect, it } from 'vitest'
import { lookupPointVocab } from './pointVocabulary'

// The vocabulary is the deterministic replacement for the (unstable) LLM
// suggest path — its contract is: hit → sensible key+unit; miss → null (the
// caller keeps the slug). False hits are worse than misses, so the tests pin
// both directions on realistic PLC point names.

describe('lookupPointVocab', () => {
  // ── hits: realistic CamelCase / snake_case / dotted spellings ──────────
  it.each([
    // [point name, expected key, expected unit]
    ['MotorCurrent', 'motor_current_a', 'A'],
    ['Motor_Current_A', 'motor_current_a', 'A'],
    ['motorCurrentA', 'motor_current_a', 'A'],
    ['OilTemp', 'oil_temp', 'degC'],
    ['HydraulicOilTemp_SP1', 'oil_temp', 'degC'],
    ['OilPressure', 'oil_pressure_bar', 'bar'],
    ['SlideVibration', 'slide_vibration', 'mm/s'],
    ['Pump.Vibration', 'pump_vibration', 'mm/s'],
    ['vib_bearing_02', 'bearing_vibration', 'mm/s'], // 'vibbearing' variant beats generic 'vib'
    ['BearingVib', 'bearing_vibration', 'mm/s'], // longest wins over 'vib'
    ['CycleTime', 'cycle_time_s', 's'],
    ['Vacuum', 'vacuum_kpa', 'kPa'],
    ['vacuum_kPa', 'vacuum_kpa', 'kPa'],
    ['BeltSpeed', 'belt_speed_mps', 'm/s'],
    ['ServoTemp', 'servo_temp', 'degC'],
    ['GoodPartCount', 'count', ''], // 'count' hits, generic unit
    ['NGCount', 'ng_count', ''],
    ['FaultCode', 'fault_code', ''],
    ['OperatingMode', 'mode', ''],
    ['SteamPressure', 'steam_pressure_bar', 'bar'],
    ['TankLevel', 'tank_level', '%'],
    ['PowerFactor', 'power_factor', ''],
    ['Humidity', 'humidity_pct', '%RH'],
    ['PHValue', 'ph', 'pH'],
    ['DewPoint', 'dew_point_degC', 'degC'],
    ['CoolantFlow', 'coolant_flow_lpm', 'L/min'],
    ['SpindleSpeed', 'spindle_speed_rpm', 'rpm'],
    ['TorqueNm', 'torque_nm', 'Nm'],
    ['HumiStation.Level', 'level', '%'], // generic level fallback
  ])('maps %s → %s (%s)', (name, key, unit) => {
    const m = lookupPointVocab(name)
    expect(m).not.toBeNull()
    expect(m!.key).toBe(key)
    expect(m!.unit).toBe(unit)
  })

  // ── longest-pattern-wins disambiguation ────────────────────────────────
  it('prefers the longest matching pattern', () => {
    // 'motorcurrent' must beat 'current'
    expect(lookupPointVocab('MainMotorCurrent')!.key).toBe('motor_current_a')
    // 'oiltemp' must beat 'temp'
    expect(lookupPointVocab('GearboxOilTemp')!.key).toBe('oil_temp')
    // 'vibrationaccel' must beat 'vibration'
    expect(lookupPointVocab('VibrationAccel')!.key).toBe('vibration_g')
  })

  // ── misses: must stay null (slug fallback is better than a wrong hit) ──
  it.each([
    'AI_3_7', // opaque channel number
    'Xyzzy', // nonsense
    'ProductionLine', // asset-ish name, not a physical quantity
  ])('leaves %s alone when ambiguous', (name) => {
    expect(lookupPointVocab(name)).toBeNull()
  })

  it('maps unambiguous dimension names', () => {
    expect(lookupPointVocab('Diameter2')!.key).toBe('diameter_mm')
    expect(lookupPointVocab('ThicknessA')!.key).toBe('thickness_mm')
  })

  // ── empty / garbage input ───────────────────────────────────────────────
  it('handles empty input', () => {
    expect(lookupPointVocab('')).toBeNull()
    expect(lookupPointVocab('///')).toBeNull()
    expect(lookupPointVocab('___')).toBeNull()
  })

  // ── description is bilingual, key is snake_case ─────────────────────────
  it('returns snake_case keys and bilingual descriptions', () => {
    const m = lookupPointVocab('OilTemp')!
    expect(m.key).toMatch(/^[a-z][a-z0-9_]*$/)
    expect(m.desc).toContain('油温')
    expect(m.desc).toContain('Oil')
  })
})

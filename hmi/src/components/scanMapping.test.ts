import { describe, expect, it } from 'vitest'
import type { DiscoveredPoint } from '../api'
import {
  applyConfirmedMappingSnapshot, buildConfirmedMappings, defaultModbusDecode,
  modbusWordOrderEnabled, validModbusDecode, type MappingContext,
} from './scanMapping'

function point(ref: string, evidence: Record<string, unknown> = {}): DiscoveredPoint {
  return { ref, path: ref, value_type: 'float', current_value: 2.546, evidence }
}

function context(overrides: Partial<MappingContext> = {}): MappingContext {
  return { kind: 'rest', responsePath: 'records', timestampField: 'meta.ts', topic: '', decodes: {}, ...overrides }
}

const draft = { metric_key: ' temp ', unit: ' degC ', description: ' Motor temperature ' }

type TestMetric = { key: string; unit: string; description: string; norm_max: string }
const blankMetric = (): TestMetric => ({ key: '', unit: '', description: '', norm_max: '' })
const confirmedMapping = (metric_key: string, ref: string) => ({
  metric_key, ref, path: ref, unit: 'mm/s', description: 'Scanned', current_value: 2.546,
})

describe('confirmed connector mappings', () => {
  it('keeps legacy OPC UA points mappable and requires field paths for REST/MQTT', () => {
    expect(buildConfirmedMappings([point('ns=2;i=1')], { 'ns=2;i=1': draft },
      context({ kind: 'opcua', responsePath: '', timestampField: '' }))).toHaveLength(1)
    expect(buildConfirmedMappings([point('rest:records:missing')], { 'rest:records:missing': draft },
      context())).toEqual([])
  })

  it('rejects cross-record REST points and builds nested runnable mappings', () => {
    const selected = point('rest:records:payload.temp', {
      mappable: true, response_path: 'records', field_path: 'payload.temp',
    })
    const other = point('rest:other:value', {
      mappable: true, response_path: 'other', field_path: 'value',
    })
    const result = buildConfirmedMappings([selected, other], {
      [selected.ref]: draft, [other.ref]: draft,
    }, context())
    expect(result).toEqual([expect.objectContaining({
      ref: 'payload.temp', metric_key: 'temp', unit: 'degC', response_path: 'records',
      timestamp_field: 'meta.ts',
    })])
    expect(buildConfirmedMappings([selected], { [selected.ref]: draft },
      context({ responsePath: '' }))).toEqual([])
  })

  it('never combines fields from different MQTT topics', () => {
    const a = point('mqtt:line/a:payload.temp', {
      mappable: true, topic: 'line/a', response_path: '', field_path: 'payload.temp',
    })
    const b = point('mqtt:line/b:payload.temp', {
      mappable: true, topic: 'line/b', response_path: '', field_path: 'payload.temp',
    })
    expect(buildConfirmedMappings([a, b], { [a.ref]: draft, [b.ref]: draft },
      context({ kind: 'mqtt', topic: 'line/a', responsePath: '' })))
      .toEqual([expect.objectContaining({ topic: 'line/a', ref: 'payload.temp' })])
  })

  it('requires explicit valid Modbus decoding, including bool areas and 32-bit word order', () => {
    const register = point('holding_registers:1', { mappable: true })
    const coil = point('coils:0', { mappable: true })
    const pending = defaultModbusDecode(register)
    const confirmed = { ...pending, data_type: 'float32' as const, confirmed: true }
    expect(validModbusDecode(register, confirmed)).toBe(true)
    expect(validModbusDecode(register, { ...confirmed, word_order: 'big', data_type: 'uint16' })).toBe(true)
    expect(validModbusDecode(register, { ...confirmed, data_type: 'uint16', word_order: 'little' })).toBe(false)
    expect(validModbusDecode(register, { ...confirmed, word_order: 'big', data_type: 'float32' })).toBe(true)
    expect(validModbusDecode(register, { ...pending, data_type: 'uint16', word_order: 'little' })).toBe(false)
    expect(validModbusDecode(coil, pending)).toBe(false)
    expect(validModbusDecode(coil, { ...pending, data_type: 'bool' })).toBe(true)
    expect(validModbusDecode(coil, { ...pending, data_type: 'uint16' })).toBe(false)
    // DOM number controls can produce numeric or empty runtime values even
    // though the persisted draft is a string; neither may crash rendering.
    expect(validModbusDecode(register, { ...confirmed, scale: 0.01 as unknown as string })).toBe(true)
    expect(validModbusDecode(register, { ...confirmed, scale: '' })).toBe(false)
    expect(validModbusDecode(register, { ...confirmed, offset: '' })).toBe(false)
    expect(validModbusDecode(register, { ...confirmed, scale: 'not-a-number' })).toBe(false)
    expect(modbusWordOrderEnabled({ ...confirmed, data_type: 'float32' })).toBe(true)
    expect(modbusWordOrderEnabled({ ...confirmed, data_type: 'int16' })).toBe(false)
    expect(modbusWordOrderEnabled({ ...confirmed, data_type: 'bool' })).toBe(false)

    const decodes = { [register.ref]: { ...confirmed, confirmed: false } }
    expect(buildConfirmedMappings([register], { [register.ref]: draft },
      context({ kind: 'modbus', responsePath: '', timestampField: '', decodes }))).toHaveLength(0)
    decodes[register.ref] = { ...confirmed, word_order: 'little' }
    expect(buildConfirmedMappings([register], { [register.ref]: draft },
      context({ kind: 'modbus', responsePath: '', timestampField: '', decodes })))
      .toEqual([expect.objectContaining({ register: expect.objectContaining({
        address: 1, type: 'float32', word_order: 'little', scale: 1, offset: 0,
      }) })])
  })

  it('replaces the previous automatic snapshot without removing manual configuration', () => {
    const first = applyConfirmedMappingSnapshot('rest', [blankMetric()], '',
      [confirmedMapping('invalid_value', 'payload.bad')], [], blankMetric)
    expect(first.metrics).toEqual([{ key: 'invalid_value', unit: 'mm/s',
      description: 'Scanned', norm_max: '' }])
    expect(first.mappingText).toBe('invalid_value=payload.bad')

    const manual: TestMetric = { key: 'manual_temp', unit: 'degC', description: 'Manual', norm_max: '80' }
    const second = applyConfirmedMappingSnapshot('rest',
      [...first.metrics, manual], `${first.mappingText}\nmanual_temp=payload.temp`,
      [confirmedMapping('slide_vibration', 'payload.vibration')], first.appliedMetricKeys, blankMetric)
    expect(second.metrics.map((metric) => metric.key)).toEqual(['manual_temp', 'slide_vibration'])
    expect(second.metrics[1].norm_max).toBe('')
    expect(second.mappingText).toBe('manual_temp=payload.temp\nslide_vibration=payload.vibration')
  })

  it('preserves thresholds for a reconfirmed key and de-duplicates manual key collisions', () => {
    const first = applyConfirmedMappingSnapshot('opcua', [blankMetric()], '',
      [confirmedMapping('vibration', 'ns=2;i=1')], [], blankMetric)
    first.metrics[0].norm_max = '4.5'
    const manual: TestMetric = { key: 'pressure', unit: 'bar', description: 'Manual', norm_max: '7' }
    const replaced = applyConfirmedMappingSnapshot('opcua', [...first.metrics, manual],
      `${first.mappingText}\npressure=ns=2;i=9`, [confirmedMapping('vibration', 'ns=2;i=2')],
      first.appliedMetricKeys, blankMetric)
    expect(replaced.metrics).toEqual([
      manual, { ...first.metrics[0], unit: 'mm/s', description: 'Scanned', norm_max: '4.5' },
    ])
    expect(replaced.mappingText).toBe('pressure=ns=2;i=9\nvibration=ns=2;i=2')

    const collision = applyConfirmedMappingSnapshot('opcua', [manual], 'pressure=ns=2;i=9',
      [confirmedMapping('pressure', 'ns=2;i=10')], [], blankMetric)
    expect(collision.metrics.map((metric) => metric.key)).toEqual(['pressure', 'pressure_2'])
    expect(collision.mappingText).toBe('pressure=ns=2;i=9\npressure_2=ns=2;i=10')

    const duplicateSelection = applyConfirmedMappingSnapshot('opcua', replaced.metrics,
      replaced.mappingText, [confirmedMapping('vibration', 'ns=2;i=2'),
        confirmedMapping('vibration', 'ns=2;i=3')], replaced.appliedMetricKeys, blankMetric)
    expect(duplicateSelection.metrics.map((metric) => metric.key)).toEqual([
      'pressure', 'vibration', 'vibration_2',
    ])
    expect(duplicateSelection.metrics[1].norm_max).toBe('4.5')
    expect(duplicateSelection.metrics[2].norm_max).toBe('')
    expect(duplicateSelection.mappingText).toBe(
      'pressure=ns=2;i=9\nvibration=ns=2;i=2\nvibration_2=ns=2;i=3')
  })

  it('builds a complete Modbus register snapshot and keeps its keys aligned', () => {
    const mapping = { ...confirmedMapping('speed', 'holding_registers:4'),
      register: { area: 'holding_registers', address: 4, type: 'float32',
        scale: 0.1, offset: -1, word_order: 'little' } }
    const result = applyConfirmedMappingSnapshot('modbus', [blankMetric()], '', [mapping], [], blankMetric)
    expect(result.metrics.map((metric) => metric.key)).toEqual(['speed'])
    expect(result.mappingText).toBe('speed=holding_registers,4,float32,0.1,-1,little')
    expect(result.appliedMetricKeys).toEqual(['speed'])
  })
})

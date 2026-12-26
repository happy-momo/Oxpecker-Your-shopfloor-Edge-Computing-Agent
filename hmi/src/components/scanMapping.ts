import type { DiscoveredPoint } from '../api'

export interface ModbusDecode {
  data_type: 'bool' | 'uint16' | 'int16' | 'uint32' | 'int32' | 'float32'
  scale: string
  offset: string
  word_order: 'big' | 'little'
  confirmed: boolean
}

export interface ConfirmedMapping {
  ref: string
  path: string
  metric_key: string
  unit: string
  description: string
  current_value: unknown
  kind?: string
  response_path?: string
  timestamp_field?: string
  topic?: string
  register?: { area: string; address: number; type: string; scale: number; offset: number; word_order: string }
}

export interface MappingContext {
  kind: string
  responsePath: string
  timestampField: string
  topic: string
  decodes: Record<string, ModbusDecode>
}

export function defaultModbusDecode(point: DiscoveredPoint): ModbusDecode {
  const coil = point.ref.startsWith('coils:') || point.ref.startsWith('discrete_inputs:')
  return { data_type: coil ? 'bool' : 'uint16', scale: '1', offset: '0', word_order: 'big', confirmed: false }
}

export function validModbusDecode(point: DiscoveredPoint, decode: ModbusDecode): boolean {
  const coil = point.ref.startsWith('coils:') || point.ref.startsWith('discrete_inputs:')
  if (coil !== (decode.data_type === 'bool')) return false
  const scale = String(decode.scale).trim()
  const offset = String(decode.offset).trim()
  if (!scale || !offset
    || !Number.isFinite(Number(scale)) || !Number.isFinite(Number(offset))) return false
  const doubleRegister = ['uint32', 'int32', 'float32'].includes(decode.data_type)
  return doubleRegister || decode.word_order === 'big'
}

export function modbusWordOrderEnabled(decode: ModbusDecode): boolean {
  return ['uint32', 'int32', 'float32'].includes(decode.data_type)
}

export function buildConfirmedMappings(
  points: DiscoveredPoint[],
  drafts: Record<string, { metric_key: string; unit: string; description: string }>,
  context: MappingContext,
): ConfirmedMapping[] {
  const result: ConfirmedMapping[] = []
  for (const point of points) {
    const draft = drafts[point.ref]
    const mappable = point.evidence?.mappable === undefined
      ? context.kind === 'opcua' : point.evidence.mappable === true
    if (!draft?.metric_key.trim() || !mappable) continue
    const mapping: ConfirmedMapping = {
      ref: point.ref, path: point.path, metric_key: draft.metric_key.trim(),
      unit: draft.unit.trim(), description: draft.description.trim(),
      current_value: point.current_value, kind: context.kind,
    }
    if (context.kind === 'rest' || context.kind === 'mqtt') {
      if (!context.timestampField.trim()) continue
      if (context.kind === 'rest' && point.evidence?.response_path !== context.responsePath) continue
      mapping.response_path = context.kind === 'rest'
        ? context.responsePath : String(point.evidence?.response_path || '')
      mapping.timestamp_field = context.timestampField.trim()
      mapping.ref = String(point.evidence?.field_path || '')
      if (!mapping.ref) continue
      if (context.kind === 'mqtt') {
        if (!context.topic || point.evidence?.topic !== context.topic) continue
        mapping.topic = context.topic
      }
    }
    if (context.kind === 'modbus') {
      const decode = context.decodes[point.ref]
      if (!decode?.confirmed || !validModbusDecode(point, decode)) continue
      const [area, rawAddress] = point.ref.split(':')
      mapping.register = {
        area, address: Number(rawAddress), type: decode.data_type,
        scale: Number(decode.scale), offset: Number(decode.offset), word_order: decode.word_order,
      }
    }
    result.push(mapping)
  }
  return result
}

export interface ScanMetricDraft {
  key: string
  unit: string
  description: string
}

export interface ConfirmedMappingSnapshot<T extends ScanMetricDraft> {
  metrics: T[]
  mappingText: string
  appliedMetricKeys: string[]
}

/** Replace only the previous scan-applied snapshot. Metrics and mapping lines
 * outside that snapshot are operator-owned advanced configuration. */
export function applyConfirmedMappingSnapshot<T extends ScanMetricDraft>(
  kind: string,
  currentMetrics: readonly T[],
  currentMappingText: string,
  mappings: readonly ConfirmedMapping[],
  previousMetricKeys: readonly string[],
  createMetric: () => T,
): ConfirmedMappingSnapshot<T> {
  const previous = new Set(previousMetricKeys)
  const currentByKey = new Map(currentMetrics.map((metric) => [metric.key.trim(), metric]))
  const metrics = currentMetrics.filter((metric) => {
    const key = metric.key.trim()
    return Boolean(key) && !previous.has(key)
  })
  const knownKeys = new Set(metrics.map((metric) => metric.key.trim()))
  const manualMappingLines = currentMappingText.split('\n').filter((line) => {
    if (!line.trim()) return false
    const separator = line.indexOf('=')
    const target = separator < 0 ? '' : line.slice(0, separator).trim()
    return !target || !previous.has(target)
  })
  const generatedMappingLines: string[] = []
  const appliedMetricKeys: string[] = []

  for (const mapping of mappings) {
    const requestedKey = mapping.metric_key.trim()
    if (!requestedKey) continue
    const existing = previous.has(requestedKey) && !knownKeys.has(requestedKey)
      ? currentByKey.get(requestedKey) : undefined
    let key = requestedKey
    if (!existing) {
      let suffix = 2
      while (knownKeys.has(key)) key = `${requestedKey}_${suffix++}`
    }
    knownKeys.add(key)
    appliedMetricKeys.push(key)

    if (existing) {
      // Unit/description are confirmed again with the mapping. Operator-owned
      // thresholds, persistence and sampling policy survive verbatim.
      metrics.push({ ...existing, key, unit: mapping.unit, description: mapping.description })
    } else {
      metrics.push({ ...createMetric(), key, unit: mapping.unit, description: mapping.description })
    }

    if (kind === 'modbus') {
      if (!mapping.register) continue
      const r = mapping.register
      generatedMappingLines.push(
        `${key}=${r.area},${r.address},${r.type},${r.scale},${r.offset},${r.word_order}`)
    } else {
      generatedMappingLines.push(`${key}=${mapping.ref}`)
    }
  }

  return {
    metrics,
    mappingText: [...manualMappingLines, ...generatedMappingLines].join('\n'),
    appliedMetricKeys,
  }
}

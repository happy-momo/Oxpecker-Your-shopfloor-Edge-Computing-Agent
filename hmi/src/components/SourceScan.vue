<script setup lang="ts">
// SourceScan — the point auto-discovery panel inside the asset editor.
// Three-phase flow (扫描 → 建议 → 确认):
//   1. scan: POST /api/connectors/scan → token → SSE /stream/task/{token}
//      → GET /api/connectors/scan/{token} for the point list
//   2. suggest: POST /api/connectors/suggest (intent + token) → validated
//      LLM suggestions (fail-closed server-side; provider down = manual mode)
//   3. confirm: operator checks rows (suggestions prefill metric key/unit/
//      description), then Apply emits the selection to the parent editor.
//
// Nothing is saved here — the parent form + existing PUT/POST endpoints own
// persistence. Closing the panel drops all scan state (no half-saved state).
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { LoaderCircle, Radar, Sparkles, Check } from '@lucide/vue'
import {
  fetchScanResult, scanConnector, suggestMetricMappings,
  type DiscoveredPoint, type MappingSuggestion, type ScanInput, type ScanResult,
} from '../api'
import { connectionRevision, scanInput, type ConnectorDraft, type ScanScope } from './connectorDraft'
import {
  buildConfirmedMappings, defaultModbusDecode, modbusWordOrderEnabled, validModbusDecode,
  type ConfirmedMapping, type ModbusDecode,
} from './scanMapping'
export type { ConfirmedMapping } from './scanMapping'
import { connectSSE } from '../api/http'
import { apiMsg, safeApiErrorParams } from '../i18n/apiMsg'
import { lookupPointVocab } from '../utils/pointVocabulary'

const { t } = useI18n()


/** Last path segment → a legal metric_key (backend regex: [A-Za-z][A-Za-z0-9_.-]{0,63}).
 *  "Objects/IndustrialData/Temperature/Temp_Sensor_01" → "Temp_Sensor_01";
 *  "holding_registers:10" → "k_10"; empty/garbage → "point". */
function slugifyKey(path: string): string {
  const seg = (path.split('/').pop() || path).trim()
  let key = seg.replace(/[^A-Za-z0-9_.-]/g, '_')
  key = key.replace(/^[_.-]+/, '').replace(/[_.-]+$/, '')
  if (!/^[A-Za-z]/.test(key)) key = `k_${key}`
  key = key.slice(0, 64) || 'point'
  return key
}

/** Case-insensitive substring match on ref/path/value_type — AND over query
 *  tokens, so "temp motor" keeps only points matching both words. */
function matchesQuery(p: DiscoveredPoint, query: string): boolean {
  const q = query.trim().toLowerCase()
  if (!q) return true
  const haystack = `${p.ref}\n${p.path}\n${p.value_type}`.toLowerCase()
  return q.split(/\s+/).every((t) => haystack.includes(t))
}

const props = defineProps<{
  kind: 'rest' | 'mqtt' | 'opcua' | 'modbus'
  connection: ConnectorDraft
  scope: ScanScope
}>()

const emit = defineEmits<{
  /** operator pressed 应用：selected mappings go to the parent metrics form */
  apply: [mappings: ConfirmedMapping[]]
  'update:scope': [scope: ScanScope]
}>()

const SCAN_WATCHDOG_MS = 120_000
const PAGE_SIZE = 50
const PATH_UNCHOSEN = '__unchosen__'

const supported = computed(() => true)
const scanScope = computed(() => props.scope)
const revision = computed(() => connectionRevision(props.connection, props.scope))
const selectedTopic = ref('')
const responsePath = ref('')
const responsePathSelection = ref(PATH_UNCHOSEN)
const timestampField = ref('')
const decodes = ref<Record<string, ModbusDecode>>({})
const decodeDraft = ref<ModbusDecode>({ data_type: 'uint16', scale: '1', offset: '0', word_order: 'big', confirmed: false })
const recordPaths = computed(() => {
  const first = points.value.find((point) => Array.isArray(point.evidence?.record_path_candidates))
  return (first?.evidence?.record_path_candidates as string[] | undefined) || []
})
const topicOptions = computed(() => [...new Set(points.value
  .filter((point) => point.evidence?.mappable === true)
  .map((point) => String(point.evidence?.topic || '')))])
const timestampOptions = computed(() => {
  const point = points.value.find((item) => props.kind === 'mqtt'
    ? item.evidence?.topic === selectedTopic.value
    : item.evidence?.response_path === responsePath.value)
  return (point?.evidence?.timestamp_fields as string[] | undefined) || []
})
const observations = computed(() => points.value.filter((point) =>
  point.evidence?.mappable === false))
const observationGroups = computed(() => {
  const groups = new Map<string, { topic: string; count: number; lastSeen: string; reason: string; preview: string }>()
  for (const point of observations.value) {
    const key = String(point.evidence?.topic || point.evidence?.response_path || point.path)
    const current = groups.get(key)
    groups.set(key, {
      topic: key,
      count: Math.max(current?.count || 0, Number(point.evidence?.msg_count || 1)),
      lastSeen: String(point.evidence?.last_seen || current?.lastSeen || ''),
      reason: String(point.evidence?.observation_reason || 'no_timestamp'),
      preview: String(point.evidence?.payload_preview || point.current_value || current?.preview || ''),
    })
  }
  return [...groups.values()]
})
const applyReady = computed(() => {
  if (!selectedCount.value) return false
  if (props.kind === 'rest' && (responsePathSelection.value === PATH_UNCHOSEN || !timestampField.value.trim())) return false
  if (props.kind === 'mqtt' && (!selectedTopic.value || !timestampField.value.trim())) return false
  if (props.kind === 'modbus' && [...selected.value].some((ref) => {
    const point = points.value.find((item) => item.ref === ref)
    return !point || !decodes.value[ref]?.confirmed
      || !validModbusDecode(point, decodes.value[ref])
  })) return false
  return props.kind === 'opcua' || [...selected.value].every((ref) =>
    filtered.value.some((point) => point.ref === ref))
})
const protocolSummary = computed(() => props.kind === 'rest'
  ? `response_path=${responsePath.value || '(root)'} · timestamp_field=${timestampField.value || '—'}`
  : props.kind === 'mqtt' ? `topic=${selectedTopic.value || '—'} · timestamp_field=${timestampField.value || '—'}` : '')

function topicChanged(): void {
  selectTopic(selectedTopic.value)
  prefillTimestamp()
}

function updateScope(observe_s = scanScope.value.observe_s,
                      modbus_ranges = scanScope.value.modbus_ranges): void {
  emit('update:scope', { observe_s, modbus_ranges: modbus_ranges.map((range) => ({ ...range })) })
}

function updateRange(index: number, field: 'area' | 'start' | 'count', event: Event): void {
  const ranges = scanScope.value.modbus_ranges.map((range) => ({ ...range }))
  const value = (event.target as HTMLInputElement | HTMLSelectElement).value
  ranges[index] = { ...ranges[index], [field]: field === 'area' ? value : Number(value) }
  updateScope(scanScope.value.observe_s, ranges)
}

function addRange(): void {
  updateScope(scanScope.value.observe_s, [...scanScope.value.modbus_ranges,
    { area: 'holding_registers', start: 0, count: 125 }])
}

function removeRange(index: number): void {
  if (scanScope.value.modbus_ranges.length > 1) {
    updateScope(scanScope.value.observe_s,
      scanScope.value.modbus_ranges.filter((_, position) => position !== index))
  }
}

function decodeChanged(point: DiscoveredPoint): void {
  decodeFor(point).confirmed = false
}

function decodeTypes(point: DiscoveredPoint): ModbusDecode['data_type'][] {
  return point.ref.startsWith('coils:') || point.ref.startsWith('discrete_inputs:')
    ? ['bool'] : ['uint16', 'int16', 'uint32', 'int32', 'float32']
}

function applyDecode(point: DiscoveredPoint): void {
  const decode = decodeFor(point)
  if (validModbusDecode(point, decode)) decodes.value[point.ref] = { ...decode, confirmed: true }
  else scanError.value = t('scan.invalidDecode')
}


const phase = ref<'idle' | 'scanning' | 'done' | 'failed'>('idle')
const scanError = ref('')
const token = ref('')
const result = ref<ScanResult | null>(null)
const intent = ref('')
const suggesting = ref(false)
const suggestError = ref('')
const suggestions = ref<MappingSuggestion[]>([])
const selected = ref<Set<string>>(new Set())
const rowDraft = ref<Record<string, { metric_key: string; unit: string; description: string }>>({})
const page = ref(0)
const query = ref('')
let closeStream: (() => void) | null = null
let watchdog: number | null = null
let scanSequence = 0

const points = computed(() => result.value?.points || [])
function pointMappable(point: DiscoveredPoint): boolean {
  if (point.evidence?.mappable !== undefined) return point.evidence.mappable === true
  // Older OPC UA scans predate the explicit REST/MQTT mappable flag.
  return props.kind === 'opcua'
}

const filtered = computed(() => points.value.filter((point) =>
  pointMappable(point)
  && (props.kind !== 'rest'
    || (responsePathSelection.value !== PATH_UNCHOSEN
      && point.evidence?.response_path === responsePath.value))
  && (props.kind !== 'mqtt'
    || (Boolean(selectedTopic.value) && point.evidence?.topic === selectedTopic.value))
  && matchesQuery(point, query.value)))
const filterCount = computed(() => filtered.value.length)
const pageCount = computed(() => Math.max(1, Math.ceil(filtered.value.length / PAGE_SIZE)))
const pageRows = computed(() =>
  filtered.value.slice(page.value * PAGE_SIZE, (page.value + 1) * PAGE_SIZE))
const suggestionByRef = computed(() => {
  const map: Record<string, MappingSuggestion> = {}
  for (const s of suggestions.value) map[s.ref] = s
  return map
})
const selectedCount = computed(() => selected.value.size)
const allVisibleSelected = computed(() =>
  pageRows.value.length > 0 && pageRows.value.every((p) => selected.value.has(p.ref)))
const someVisibleSelected = computed(() =>
  pageRows.value.some((p) => selected.value.has(p.ref)))

watch(revision, () => { resetScan() })

function resetScan(): void {
  scanSequence += 1
  closeAll()
  phase.value = 'idle'
  scanError.value = ''
  token.value = ''
  result.value = null
  suggestions.value = []
  selected.value = new Set()
  rowDraft.value = {}
  page.value = 0
  query.value = ''
  selectedTopic.value = ''
  responsePath.value = ''
  responsePathSelection.value = PATH_UNCHOSEN
  timestampField.value = ''
  decodes.value = {}
  decodeDraft.value = { data_type: 'uint16', scale: '1', offset: '0', word_order: 'big', confirmed: false }
}

function decodeFor(point: DiscoveredPoint): ModbusDecode {
  return decodes.value[point.ref] || (decodes.value[point.ref] = defaultModbusDecode(point))
}

function applyDecodeToSelected(): void {
  const chosen = points.value.filter((point) => selected.value.has(point.ref))
  if (!chosen.length || chosen.some((point) => !validModbusDecode(point, decodeDraft.value))) {
    scanError.value = t('scan.invalidDecode')
    return
  }
  for (const point of chosen) {
    decodes.value[point.ref] = { ...decodeDraft.value, confirmed: true }
  }
  scanError.value = ''
}

function canToggle(point: DiscoveredPoint): boolean {
  return pointMappable(point)
    && (props.kind !== 'modbus' || validModbusDecode(point, decodeFor(point)))
}

function selectTopic(topic: string): void {
  if (selectedTopic.value && selectedTopic.value !== topic) {
    selected.value = new Set()
    rowDraft.value = {}
  }
  selectedTopic.value = topic
}

function prefillTimestamp(): void {
  timestampField.value = timestampOptions.value.length === 1 ? timestampOptions.value[0] : ''
}

function chooseResponsePath(path: string): void {
  responsePathSelection.value = path
  if (path === PATH_UNCHOSEN) {
    responsePath.value = ''
    timestampField.value = ''
    selected.value = new Set()
    rowDraft.value = {}
    return
  }
  responsePath.value = path
  selected.value = new Set()
  rowDraft.value = {}
  page.value = 0
  prefillTimestamp()
}

function closeAll(): void {
  if (watchdog !== null) { window.clearTimeout(watchdog); watchdog = null }
  try { closeStream?.() } catch { /* already closed */ }
  closeStream = null
}

/** Physical unit carried by the scan itself (OPC UA EngineeringUnit property). */
function scanUnit(point: DiscoveredPoint): string {
  const raw = point.evidence?.engineering_unit
  return typeof raw === 'string' ? raw.trim() : ''
}

function draftFor(point: DiscoveredPoint) {
  const existing = rowDraft.value[point.ref]
  if (existing) return existing
  const hint = suggestionByRef.value[point.ref]
  const draft = {
    metric_key: hint?.metric_key ?? '',
    unit: hint?.unit || scanUnit(point),
    description: hint?.description ?? '',
  }
  rowDraft.value[point.ref] = draft
  return draft
}

/** Auto-fill a row's metric_key from scan data. Priority ladder (most
 *  deterministic first):
 *   1. vocabulary hit  — local rules, always reproducible (no LLM)
 *   2. LLM suggestion  — optional assist; only present when suggest ran
 *   3. scan EngineeringUnit for the unit, slug for the key
 * Operator-typed values are never clobbered. Used when a row gets selected
 * (checkbox, page toggle, select-all) so keys are always ready to review and
 * still freely editable by hand. */
function prefillRow(ref: string): void {
  const point = points.value.find((p) => p.ref === ref)
  if (!point) return
  const hint = suggestionByRef.value[ref]
  // path tail first (last segment carries the point identity, e.g.
  // "Objects/PressLine/OP20/MotorCurrent" → "MotorCurrent")
  const tail = (point.path.split('/').pop() || point.path)
  const vocab = lookupPointVocab(tail) ?? lookupPointVocab(point.path)
  const draft = rowDraft.value[ref]
    ?? { metric_key: '', unit: '', description: '' }
  rowDraft.value = {
    ...rowDraft.value,
    [ref]: {
      ...draft,
      metric_key: draft.metric_key.trim()
        ? draft.metric_key : (vocab?.key || hint?.metric_key || slugifyKey(point.path)),
      unit: draft.unit.trim() ? draft.unit : (vocab?.unit || hint?.unit || scanUnit(point)),
      description: draft.description.trim()
        ? draft.description : (hint?.description || vocab?.desc || point.path),
    },
  }
}

function toggleRow(ref: string): void {
  const next = new Set(selected.value)
  const point = points.value.find((item) => item.ref === ref)
  if (!point || !filtered.value.some((item) => item.ref === ref) || !canToggle(point)) return
  if (props.kind === 'mqtt' && !selectedTopic.value) selectTopic(String(point.evidence?.topic || ''))
  if (next.has(ref)) next.delete(ref)
  else {
    next.add(ref)
    prefillRow(ref)
  }
  selected.value = next
}

function bulkToggleVisible(): void {
  const next = new Set(selected.value)
  if (allVisibleSelected.value) {
    for (const p of pageRows.value) next.delete(p.ref)
  } else {
    for (const p of pageRows.value) {
      if (!canToggle(p)) continue
      next.add(p.ref)
      prefillRow(p.ref)
    }
  }
  selected.value = next
}

function selectAllFiltered(): void {
  const next = new Set(selected.value)
  for (const p of filtered.value) {
    if (!canToggle(p)) continue
    next.add(p.ref)
    prefillRow(p.ref)
  }
  selected.value = next
}

function clearSelection(): void {
  selected.value = new Set()
}

const bulkMsg = ref('')
let bulkTimer = 0

/** Bulk button: same logic as selection-time prefill, with a report. */
function bulkPrefill(): void {
  let touched = 0
  const drafts = { ...rowDraft.value }
  for (const ref of selected.value) {
    const point = points.value.find((p) => p.ref === ref)
    if (!point) continue
    const hint = suggestionByRef.value[ref]
    const draft = drafts[ref]
      ?? { metric_key: '', unit: '', description: '' }
    if (!draft.metric_key.trim()) {
      drafts[ref] = {
        ...draft,
        metric_key: hint?.metric_key || slugifyKey(point.path),
        description: draft.description.trim()
          ? draft.description : (hint?.description || point.path),
      }
      touched += 1
    }
  }
  rowDraft.value = drafts
  if (!touched) bulkMsg.value = t('scan.bulkNone')
  else bulkMsg.value = t('scan.bulkDone', { n: touched })
  window.clearTimeout(bulkTimer)
  bulkTimer = window.setTimeout(() => { bulkMsg.value = '' }, 4000)
}

watch([filterCount, query], () => { page.value = 0 })

function apply(): void {
  const chosen = points.value.filter((point) => selected.value.has(point.ref))
  const mappings = buildConfirmedMappings(chosen, rowDraft.value, {
    kind: props.kind, responsePath: responsePath.value,
    timestampField: timestampField.value, topic: selectedTopic.value,
    decodes: decodes.value,
  })
  if (mappings.length !== chosen.length || !mappings.length) return
  emit('apply', mappings)
  resetScan()
}

function buildScanInput(): ScanInput {
  return scanInput(props.connection, scanScope.value)
}

async function startScan(): Promise<void> {
  if (phase.value === 'scanning') return
  resetScan()
  const sequence = scanSequence
  const requestRevision = revision.value
  phase.value = 'scanning'
  watchdog = window.setTimeout(() => {
    if (sequence === scanSequence && phase.value === 'scanning') {
      scanError.value = t('scan.timeout')
      phase.value = 'failed'
      closeAll()
    }
  }, SCAN_WATCHDOG_MS)
  const current = () => sequence === scanSequence && requestRevision === revision.value
  try {
    const r = await scanConnector(buildScanInput())
    if (!current()) return
    token.value = r.token
    closeStream = connectSSE(`/stream/task/${r.token}`, (kind, data) => {
      if (!current() || kind !== 'task' || !data || typeof data !== 'object') return
      const payload = data as {
        phase?: string
        error?: string
        code?: string
        error_params?: unknown
        kind?: string
      }
      if (payload.kind !== 'scan') return
      if (payload.phase === 'done') {
        void finishScan(sequence, requestRevision, r.token)
      } else if (payload.phase === 'failed') {
        const error = new Error(payload.error || t('scan.failed'))
        scanError.value = apiMsg(
          payload.code ? Object.assign(error, { code: payload.code }) : error,
          safeApiErrorParams(payload.error_params),
        )
        phase.value = 'failed'
        closeAll()
      }
    }, () => { /* SSE health bump — the watchdog is the honest bound */ })
  } catch (e) {
    if (!current()) return
    scanError.value = apiMsg(e)
    phase.value = 'failed'
    closeAll()
  }
}

async function finishScan(sequence: number, requestRevision: string, requestToken: string): Promise<void> {
  if (sequence !== scanSequence || requestRevision !== revision.value) return
  closeAll()
  try {
    const scan = await fetchScanResult(requestToken)
    if (sequence !== scanSequence || requestRevision !== revision.value) return
    result.value = scan
    if (props.kind === 'rest') {
      const first = scan.points.find((point) => point.evidence?.mappable !== false)
      const candidates = first?.evidence?.record_path_candidates
      if (Array.isArray(candidates) && candidates.length === 1) chooseResponsePath(String(candidates[0]))
    }
    phase.value = 'done'
  } catch (e) {
    if (sequence !== scanSequence || requestRevision !== revision.value) return
    scanError.value = apiMsg(e)
    phase.value = 'failed'
  }
}

async function requestSuggestions(): Promise<void> {
  if (suggesting.value || !token.value) return
  suggesting.value = true
  suggestError.value = ''
  try {
    const set = await suggestMetricMappings(token.value, intent.value)
    if (set.error) {
      suggestError.value = set.error
      suggestions.value = []
    } else {
      suggestions.value = set.suggestions
      if (set.dropped > 0) {
        suggestError.value = t('scan.dropped', { n: set.dropped })
      }
      // pre-select confident suggestions for the operator to review; drafts
      // reset so AI-provided key/unit/description land in the row inputs
      const selectable = new Set(filtered.value.map((point) => point.ref))
      const next = new Set<string>()
      for (const s of set.suggestions) {
        if (s.confidence >= 0.6 && selectable.has(s.ref)) next.add(s.ref)
      }
      selected.value = next
      rowDraft.value = {}
      for (const ref of next) prefillRow(ref)
    }
  } catch (e) {
    suggestError.value = apiMsg(e)
  } finally {
    suggesting.value = false
  }
}

onBeforeUnmount(closeAll)

defineExpose({ resetScan, startScan })
</script>

<template>
  <section v-if="supported" class="scan" :aria-label="$t('scan.title')">
    <header class="scan-head">
      <Radar :size="14" :stroke-width="1.5" aria-hidden="true" />
      <span class="scan-title">{{ $t('scan.title') }}</span>
      <span class="scan-hint">{{ $t('scan.hint') }}</span>
    </header>

    <!-- phase 1: scan trigger -->
    <div class="scan-run">
      <button type="button" class="btn" :disabled="phase === 'scanning'" @click="startScan">
        <LoaderCircle v-if="phase === 'scanning'" :size="13" :stroke-width="1.5"
          class="spin" aria-hidden="true" />
        <span>{{ phase === 'scanning' ? $t('scan.scanning') : $t('scan.start') }}</span>
      </button>
      <span v-if="phase === 'scanning'" class="scan-status mono">{{ $t('scan.connecting') }}</span>
      <span v-else-if="scanError" class="scan-err">{{ scanError }}</span>
      <span v-else-if="result" class="scan-status mono">
        {{ $t('scan.found', { n: result.found_n }) }}
      </span>
    </div>

    <details v-if="kind === 'mqtt' || kind === 'modbus'" class="scan-assist">
      <summary>{{ $t('scan.scanOptions') }}</summary>
      <label v-if="kind === 'mqtt'" class="scan-option">{{ $t('scan.observeSeconds') }}
        <input :value="scanScope.observe_s" class="input" type="number" min="3" max="60"
          @change="updateScope(Number(($event.target as HTMLInputElement).value))">
      </label>
      <div v-else class="scan-ranges">
        <div v-for="(range, index) in scanScope.modbus_ranges" :key="index" class="scan-range">
          <select :value="range.area" class="input" @change="updateRange(index, 'area', $event)">
            <option value="holding_registers">holding_registers</option><option value="input_registers">input_registers</option>
            <option value="coils">coils</option><option value="discrete_inputs">discrete_inputs</option>
          </select>
          <input :value="range.start" class="input" type="number" min="0" max="65535" aria-label="start" @change="updateRange(index, 'start', $event)">
          <input :value="range.count" class="input" type="number" min="1" max="2000" aria-label="count" @change="updateRange(index, 'count', $event)">
          <button type="button" class="btn btn-sm" :disabled="scanScope.modbus_ranges.length === 1" @click="removeRange(index)">{{ $t('common.delete') }}</button>
        </div>
        <button type="button" class="btn btn-sm" @click="addRange">{{ $t('scan.addRange') }}</button>
      </div>
    </details>

    <!-- phase 2: point table + suggestion -->
    <template v-if="result">
      <div v-if="kind === 'rest' || kind === 'mqtt'" class="scan-mapping">
        <label v-if="kind === 'rest'">response_path
          <select class="input" :value="responsePathSelection" @change="chooseResponsePath(($event.target as HTMLSelectElement).value)">
            <option :value="PATH_UNCHOSEN" disabled>{{ $t('scan.chooseRecordPath') }}</option>
            <option v-for="path in recordPaths" :key="path" :value="path">{{ path || '(root)' }}</option>
          </select>
        </label>
        <label v-else>topic
          <select v-model="selectedTopic" class="input" @change="topicChanged">
            <option value="" disabled>{{ $t('scan.chooseTopic') }}</option>
            <option v-for="topic in topicOptions" :key="topic" :value="topic">{{ topic }}</option>
          </select>
        </label>
        <label>timestamp_field
          <select v-if="timestampOptions.length" v-model="timestampField" class="input">
            <option value="" disabled>{{ $t('scan.chooseTimestamp') }}</option>
            <option v-for="path in timestampOptions" :key="path" :value="path">{{ path }}</option>
          </select>
          <input v-else v-model="timestampField" class="input" placeholder="payload.ts">
        </label>
        <code class="scan-summary">{{ protocolSummary }}</code>
      </div>
      <section v-if="observationGroups.length" class="scan-observations" aria-label="Observed topics">
        <p class="scan-note">{{ $t('scan.observedOnly', { n: observationGroups.length }) }}</p>
        <div v-for="observation in observationGroups" :key="observation.topic" class="scan-observation">
          <code>{{ observation.topic }}</code>
          <span>{{ $t(`scan.${observation.reason}`) }} · {{ $t('scan.msgCount', { n: observation.count }) }}</span>
          <small>{{ observation.lastSeen }} · {{ observation.preview }}</small>
        </div>
      </section>
      <div v-if="kind === 'modbus'" class="scan-decode">
        <select v-model="decodeDraft.data_type" class="input">
          <option value="uint16">uint16</option><option value="int16">int16</option><option value="uint32">uint32</option>
          <option value="int32">int32</option><option value="float32">float32</option><option value="bool">bool</option>
        </select>
        <input v-model="decodeDraft.scale" class="input" type="number" step="any" aria-label="scale">
        <input v-model="decodeDraft.offset" class="input" type="number" step="any" aria-label="offset">
        <select v-model="decodeDraft.word_order" class="input"><option value="big">big</option><option value="little">little</option></select>
        <button type="button" class="btn btn-sm" :disabled="!selectedCount" @click="applyDecodeToSelected">{{ $t('scan.confirmSelectedDecode') }}</button>
      </div>

      <!-- filter + bulk toolbar -->
      <div class="scan-toolbar">
        <input v-model="query" class="input filter" type="text"
          :placeholder="$t('scan.filterPh')" maxlength="80">
        <span class="mono filter-count">{{ filterCount }} / {{ points.length }}</span>
        <button type="button" class="btn btn-sm" :disabled="filterCount === 0" @click="selectAllFiltered">{{ $t('scan.selectAll') }}</button>
        <button type="button" class="btn btn-sm" :disabled="selectedCount === 0" @click="clearSelection">{{ $t('scan.clearSelection') }}</button>
        <button type="button" class="btn btn-sm" :disabled="selectedCount === 0" @click="bulkPrefill">{{ $t('scan.prefill') }}</button>
        <span v-if="bulkMsg" class="bulk-msg">{{ bulkMsg }}</span>
      </div>

      <!-- optional AI assist: demoted to a collapsed secondary block. The main
           path (vocab prefill + slug) needs no LLM and never blocks here; the
           assist only refines semantic mapping for obscure point names. -->
      <details class="scan-assist">
        <summary>
          <Sparkles :size="13" :stroke-width="1.5" aria-hidden="true" />
          <span>{{ $t('scan.assistTitle') }}</span>
          <span class="scan-assist-hint">{{ $t('scan.assistHint') }}</span>
        </summary>
        <div class="scan-suggest">
          <input
            v-model="intent"
            class="input intent"
            type="text"
            :placeholder="$t('scan.intentPh')"
            maxlength="120"
          >
          <button type="button" class="btn" :disabled="suggesting || !intent.trim()" @click="requestSuggestions">
            <span>{{ suggesting ? $t('scan.suggesting') : $t('scan.suggest') }}</span>
          </button>
        </div>
        <p v-if="suggestError" class="scan-err">{{ suggestError }}</p>
      </details>

      <div class="scan-table" role="region" :aria-label="$t('scan.tableAria')">
        <table class="tbl">
          <thead>
            <tr>
              <th class="col-check">
                <input type="checkbox" :checked="allVisibleSelected"
                  :indeterminate="(allVisibleSelected ? undefined : (someVisibleSelected ? true : undefined))"
                  :title="$t('scan.togglePage')" @change="bulkToggleVisible">
              </th>
              <th>{{ $t('scan.colPath') }}</th>
              <th class="col-type">{{ $t('scan.colType') }}</th>
              <th class="col-value">{{ $t('scan.colValue') }}</th>
              <th v-if="kind === 'modbus'">scale / offset / word_order</th>
              <th>{{ $t('scan.colKey') }}</th>
              <th class="col-unit">{{ $t('scan.colUnit') }}</th>
              <th>{{ $t('scan.colDesc') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="point in pageRows" :key="point.ref"
              :class="{ row: true, 'row-on': selected.has(point.ref) }">
              <td class="col-check">
                <input type="checkbox" :checked="selected.has(point.ref)" :disabled="!canToggle(point)" @change="toggleRow(point.ref)">
              </td>
              <td class="mono path" :title="point.ref">
                {{ point.path }}
                <span v-if="suggestionByRef[point.ref]" class="badge"
                  :class="suggestionByRef[point.ref].confidence < 0.6 ? 'badge-low' : 'badge-hi'">
                  AI {{ Math.round(suggestionByRef[point.ref].confidence * 100) }}%
                </span>
              </td>
              <td class="mono col-type">{{ point.value_type }}
                <small v-if="point.evidence?.constant" class="scan-observed">{{ $t('scan.constantRaw') }}</small>
                <small v-if="kind === 'modbus'" class="scan-observed">{{ decodes[point.ref]?.confirmed ? $t('scan.decodeConfirmed') : $t('scan.decodePending') }}</small>
              </td>
              <td class="mono col-value" :title="String(point.current_value)">{{ point.current_value }}</td>
              <td v-if="kind === 'modbus'" class="decode-cell">
                <select v-model="decodeFor(point).data_type" class="input" :disabled="!selected.has(point.ref)" @change="decodeChanged(point)">
                  <option v-for="type in decodeTypes(point)" :key="type" :value="type">{{ type }}</option>
                </select>
                <input v-model="decodeFor(point).scale" class="input" type="text" inputmode="decimal" aria-label="scale" :disabled="!selected.has(point.ref)" @input="decodeChanged(point)">
                <input v-model="decodeFor(point).offset" class="input" type="text" inputmode="decimal" aria-label="offset" :disabled="!selected.has(point.ref)" @input="decodeChanged(point)">
                <select v-model="decodeFor(point).word_order" class="input" :disabled="!selected.has(point.ref) || !modbusWordOrderEnabled(decodeFor(point))" @change="decodeChanged(point)"><option value="big">big</option><option value="little">little</option></select>
                <button v-if="selected.has(point.ref)" type="button" class="btn btn-sm" @click="applyDecode(point)">{{ $t('scan.confirmDecode') }}</button>
              </td>
              <td>
                <input v-model="draftFor(point).metric_key" class="input" type="text"
                  placeholder="metric_key" maxlength="64">
              </td>
              <td class="col-unit">
                <input v-model="draftFor(point).unit" class="input" type="text"
                  :placeholder="$t('scan.unitPh')" maxlength="32">
              </td>
              <td>
                <input v-model="draftFor(point).description" class="input" type="text"
                  :placeholder="$t('scan.descPh')" maxlength="80">
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <footer class="scan-foot">
        <div class="pager" v-if="pageCount > 1">
          <button type="button" class="btn btn-sm" :disabled="page === 0" @click="page--">{{ $t('asset.prevPage') }}</button>
          <span class="mono page-ind">{{ page + 1 }} / {{ pageCount }}</span>
          <button type="button" class="btn btn-sm" :disabled="page >= pageCount - 1" @click="page++">{{ $t('asset.nextPage') }}</button>
        </div>
        <span v-if="selectedCount && !applyReady" class="scan-err">{{ $t('scan.applyPrerequisites') }}</span>
        <button type="button" class="btn btn-apply" :disabled="!applyReady" @click="apply">
          <Check :size="13" :stroke-width="1.5" aria-hidden="true" />
          <span>{{ $t('scan.apply', { n: selectedCount }) }}</span>
        </button>
      </footer>
    </template>
  </section>
</template>

<style scoped>
.scan { border: 1px solid var(--line-2); border-radius: var(--r-m);
  padding: 12px 14px; display: flex; flex-direction: column; gap: 10px;
  background: var(--bg1); }
.scan-head { display: flex; align-items: center; gap: 8px; color: var(--tx-dim); }
.scan-title { color: var(--tx); font-size: 12.5px; font-weight: 600; }
.scan-hint { font-size: var(--fs-body); }
.scan-run { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.scan-status { font-size: var(--fs-meta); color: var(--tx-dim); }
.scan-err { font-size: var(--fs-body); color: var(--warn); }
.scan-suggest { display: flex; gap: 8px; flex-wrap: wrap; }
.intent { flex: 1; min-width: 220px; }

/* demoted AI assist: quiet collapsed strip, clearly optional */
.scan-assist { border: 1px dashed var(--line-2); border-radius: var(--r-m);
  padding: 6px 10px; }
.scan-assist summary { display: flex; align-items: center; gap: 7px;
  cursor: pointer; color: var(--tx-dim); font-size: var(--fs-body);
  list-style: none; user-select: none; }
.scan-assist summary::-webkit-details-marker { display: none; }
.scan-assist summary:hover { color: var(--tx); }
.scan-assist-hint { font-size: var(--fs-meta); color: var(--tx-dim); }
.scan-assist .scan-suggest { margin-top: 8px; }

.scan-toolbar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.filter { flex: 1; min-width: 200px; }
.filter-count { font-size: var(--fs-meta); color: var(--tx-dim); white-space: nowrap; }
.bulk-msg { font-size: var(--fs-body); color: var(--cyan); }

.badge { display: inline-block; margin-left: 6px; padding: 1px 8px; border-radius: var(--r-pill);
  font-size: var(--fs-meta); line-height: 1.4; vertical-align: middle; border: 1px solid var(--line-2); }
.badge-hi { color: var(--cyan); border-color: var(--cyan-dim); }
.badge-low { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 40%, transparent); }

.btn { display: inline-flex; align-items: center; gap: 6px;
  border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: 12px; padding: 6px 12px; border-radius: var(--r-pill);
  cursor: pointer; letter-spacing: .04em; min-height: 34px; white-space: nowrap;
  transition: var(--motion); }
.btn:hover:not(:disabled) { background: var(--bg3); border-color: var(--cyan-dim); color: var(--tx-hi); }
.btn:active:not(:disabled) { transform: scale(0.96); }
.btn:disabled { opacity: .6; cursor: default; transform: none; }
.btn-sm { min-height: 34px; padding: 4px 10px; font-size: var(--fs-body); }
.btn-apply { border-color: var(--cyan-dim); color: var(--cyan); }

.input { background: var(--bg2); border: 1px solid var(--line-2); color: var(--tx);
  border-radius: var(--r-m); font-size: 12px; padding: 6px 10px; width: 100%;
  min-width: 0; box-shadow: inset 0 1px 2px rgba(2, 6, 12, 0.3);
  transition: border-color .15s var(--ease-out), box-shadow .2s var(--ease-out); }
.input:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }

.scan-table { overflow: auto; max-height: 320px; border: 1px solid var(--line-1);
  border-radius: var(--r-m); }
.tbl { width: 100%; min-width: 760px; border-collapse: collapse; font-size: var(--fs-body); }
.tbl th { text-align: left; font-weight: 600; color: var(--tx-dim); font-size: var(--fs-meta);
  padding: 6px 8px; border-bottom: 1px solid var(--line-2); position: sticky; top: 0;
  background: var(--bg2); white-space: nowrap; }
.tbl td { padding: 5px 8px; border-bottom: 1px solid var(--line-1); vertical-align: middle; }
.row-on { background: color-mix(in srgb, var(--cyan) 7%, transparent); }
.col-check { width: 28px; text-align: center; }
.col-type { width: 52px; color: var(--tx-dim); }
.col-value { width: 90px; color: var(--tx-dim); max-width: 90px;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.col-unit { width: 90px; }
.path { max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.scan-mapping, .scan-decode, .scan-range { display: flex; gap: 8px; align-items: end; flex-wrap: wrap; }
.scan-mapping label { flex: 1; min-width: 180px; color: var(--tx-dim); font-size: var(--fs-body); }
.scan-summary { overflow-wrap: anywhere; color: var(--tx-dim); font-size: var(--fs-meta); }
.scan-option { display: grid; gap: 5px; margin-top: 8px; }
.scan-ranges { display: grid; gap: 8px; margin-top: 8px; }
.scan-range .input { width: 150px; }
.scan-decode .input { width: 130px; }
.decode-cell { min-width: 320px; }
.decode-cell .input { width: 80px; margin: 2px; }
.scan-observed { display: block; color: var(--tx-dim); font-size: var(--fs-meta); white-space: normal; }
.scan-note { margin: 0; color: var(--tx-dim); font-size: var(--fs-body); }
.scan-observations { display: grid; gap: 6px; padding: 8px 10px; border: 1px dashed var(--line-2); border-radius: var(--r-m); }
.scan-observation { display: grid; gap: 3px; color: var(--tx-dim); font-size: var(--fs-body); }
.scan-observation code, .scan-observation small { overflow-wrap: anywhere; }
.scan-foot { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
.pager { display: flex; align-items: center; gap: 8px; }
.page-ind { font-size: var(--fs-meta); color: var(--tx-dim); }

.spin { animation: rot 1s linear infinite; }
@keyframes rot { to { transform: rotate(360deg); } }

@media (prefers-reduced-motion: reduce) { .spin { animation: none !important; } }
</style>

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
import { connectSSE } from '../api/http'
import { apiMsg } from '../i18n/apiMsg'
import { lookupPointVocab } from '../utils/pointVocabulary'

const { t } = useI18n()

// a confirmed mapping row: one discovered point + operator-set identity.
// `current_value` is carried through so the parent editor can seed a
// reasonable norm band from the scan's observed value (no free text needed
// to save a scan-configured asset).
export interface ConfirmedMapping {
  ref: string
  path: string
  metric_key: string
  unit: string
  description: string
  current_value: unknown
}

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
  /** connector kind chosen in the parent editor (drives the scan form) */
  kind: 'rest' | 'mqtt' | 'opcua' | 'modbus'
  url: string
  topic: string
  credentialId: string
  timeoutS: string
  modbusUnitId: string
}>()

const emit = defineEmits<{
  /** operator pressed 应用：selected mappings go to the parent metrics form */
  apply: [mappings: ConfirmedMapping[]]
}>()

const SCAN_WATCHDOG_MS = 120_000
const PAGE_SIZE = 50

const supported = computed(() =>
  props.kind === 'opcua' || props.kind === 'modbus' || props.kind === 'mqtt')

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

const points = computed(() => result.value?.points || [])
const filtered = computed(() =>
  query.value.trim() ? points.value.filter((p) => matchesQuery(p, query.value)) : points.value)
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

function resetScan(): void {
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
      next.add(p.ref)
      prefillRow(p.ref)
    }
  }
  selected.value = next
}

function selectAllFiltered(): void {
  const next = new Set(selected.value)
  for (const p of filtered.value) {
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
  const mappings: ConfirmedMapping[] = []
  for (const ref of selected.value) {
    const point = points.value.find((p) => p.ref === ref)
    if (!point) continue
    const draft = rowDraft.value[ref]
    if (!draft?.metric_key.trim()) continue
    mappings.push({
      ref,
      path: point.path,
      metric_key: draft.metric_key.trim(),
      unit: draft.unit.trim(),
      description: draft.description.trim(),
      current_value: point.current_value,
    })
  }
  if (!mappings.length) return
  emit('apply', mappings)
  resetScan()
}

function buildScanInput(): ScanInput {
  const base: ScanInput = {
    kind: props.kind as ScanInput['kind'],
    url: props.url.trim(),
    credential_id: props.credentialId.trim(),
    params: { timeout_s: Number(props.timeoutS) || 10 },
    max_points: 500,
  }
  if (props.kind === 'mqtt') {
    base.topic = props.topic.trim()
    base.observe_s = 10
  }
  if (props.kind === 'modbus') {
    base.params = {
      timeout_s: Number(props.timeoutS) || 10,
      unit_id: Number(props.modbusUnitId) || 1,
    }
    base.modbus_ranges = [{ area: 'holding_registers', start: 0, count: 125 }]
  }
  return base
}

async function startScan(): Promise<void> {
  if (phase.value === 'scanning') return
  resetScan()
  phase.value = 'scanning'
  watchdog = window.setTimeout(() => {
    if (phase.value === 'scanning') {
      scanError.value = t('scan.timeout')
      phase.value = 'failed'
      closeAll()
    }
  }, SCAN_WATCHDOG_MS)
  try {
    const r = await scanConnector(buildScanInput())
    token.value = r.token
    closeStream = connectSSE(`/stream/task/${token.value}`, (kind, data) => {
      if (kind !== 'task' || !data || typeof data !== 'object') return
      const payload = data as { phase?: string; error?: string; kind?: string }
      if (payload.kind !== 'scan') return
      if (payload.phase === 'done') {
        finishScan()
      } else if (payload.phase === 'failed') {
        scanError.value = payload.error || t('scan.failed')
        phase.value = 'failed'
        closeAll()
      }
    }, () => { /* SSE health bump — the watchdog is the honest bound */ })
  } catch (e) {
    scanError.value = apiMsg(e)
    phase.value = 'failed'
    closeAll()
  }
}

async function finishScan(): Promise<void> {
  closeAll()
  try {
    result.value = await fetchScanResult(token.value)
    phase.value = 'done'
  } catch (e) {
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
      const next = new Set<string>()
      for (const s of set.suggestions) {
        if (s.confidence >= 0.6) next.add(s.ref)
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

defineExpose({ resetScan })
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

    <!-- phase 2: point table + suggestion -->
    <template v-if="result">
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
              <th>{{ $t('scan.colKey') }}</th>
              <th class="col-unit">{{ $t('scan.colUnit') }}</th>
              <th>{{ $t('scan.colDesc') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="point in pageRows" :key="point.ref"
              :class="{ row: true, 'row-on': selected.has(point.ref) }">
              <td class="col-check">
                <input type="checkbox" :checked="selected.has(point.ref)" @change="toggleRow(point.ref)">
              </td>
              <td class="mono path" :title="point.ref">
                {{ point.path }}
                <span v-if="suggestionByRef[point.ref]" class="badge"
                  :class="suggestionByRef[point.ref].confidence < 0.6 ? 'badge-low' : 'badge-hi'">
                  AI {{ Math.round(suggestionByRef[point.ref].confidence * 100) }}%
                </span>
              </td>
              <td class="mono col-type">{{ point.value_type }}</td>
              <td class="mono col-value">{{ point.current_value }}</td>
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
        <button type="button" class="btn btn-apply" :disabled="selectedCount === 0" @click="apply">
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

.scan-foot { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
.pager { display: flex; align-items: center; gap: 8px; }
.page-ind { font-size: var(--fs-meta); color: var(--tx-dim); }

.spin { animation: rot 1s linear infinite; }
@keyframes rot { to { transform: rotate(360deg); } }

@media (prefers-reduced-motion: reduce) { .spin { animation: none !important; } }
</style>

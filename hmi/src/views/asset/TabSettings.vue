<script setup lang="ts">
// TabSettings — the 设置 tab (spec §5.2): read-only asset
// profile (描述/采样频率/分析窗口/数据源) + per-metric band editing
// (MetricBand strip + inline form → PATCH /metrics/{key}/thresholds) +
// planned-downtime windows (display) + footer 提交反馈 (textarea → sendFeedback).
//
// COPY RULE (fix F): every field states what it is — nothing is labeled 只读.
// The thresholds ARE editable (that is the point of the tab); the profile and
// downtime windows carry no edit affordance, which is honest on its own.
//
// VALIDATION (client-side, mirrors server/router_assets.py patch_thresholds):
//   * all six values must be finite numbers or empty (empty = keep current)
//   * norm_min ≤ norm_max, warn_min ≤ warn_max, crit_min ≤ crit_max
//   * crit bounds must preserve escalation order against warning and normal
//     bounds; nested bands are valid when the crit trip boundaries extend
//     beyond the warn boundaries on both sides
// Errors render inline under the form the moment they are detectable; the
// save button stays enabled so the engineer can read the message while typing.
//
// CRITICAL (Task 6 review): MetricChart watches `spec` BY REFERENCE. After a
// successful PATCH the specs are REPLACED as new objects (re-fetch asset
// metadata + rebuild the array) — never mutated in place — so both this tab's
// MetricBand strips and TabLive's MetricChart bands redraw from the new
// reference (AssetDetail re-mounts TabLive on tab switch; the store card is
// refreshed here so the live tab picks the new bands up too).
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Send } from '@lucide/vue'
import { fetchAsset, patchThresholds, sendFeedback, suggestCalibration } from '../../api'
import { loadOperator, saveOperator, cleanOperator, OPERATOR_MAX } from '../../utils/operator'
import { apiMsg } from '../../i18n/apiMsg'
import { useRuntime } from '../../stores/runtime'
import { toast } from '../../stores/toast'
import ObsPanel from '../../components/ObsPanel.vue'
import EmptyState from '../../components/EmptyState.vue'
import MetricBand from '../../components/MetricBand.vue'
import type { ThresholdBands } from '../../api'
import type { MetricSpecMeta } from '../../theme/meta'
import {
  calibrationForm,
  findThresholdBandInversion,
  parseThresholdField as parseField,
  THRESHOLD_FIELDS,
  type ThresholdForm,
} from './thresholdField'

const props = defineProps<{ assetId: string }>()

const rt = useRuntime()
const { t } = useI18n()

// ------------------------------------------------------------------ shapes --
interface DowntimeWindow {
  start?: string
  end?: string
  [k: string]: any
}
interface AssetDetail {
  asset_id?: string
  name?: string
  kind?: string
  description?: string
  sample_freq_s?: number
  window_s?: number
  source_kind?: string | null
  asset_md?: string
  downtime_windows?: DowntimeWindow[]
  metrics?: MetricSpecMeta[]
}

const detail = ref<AssetDetail | null>(null)
const loading = ref(false)
const loadError = ref('')
let seq = 0   // stale-response guard

// reactive spec objects: the reference MetricBand renders from. They are
// rebuilt (not mutated) after a PATCH so band re-renders fire by reference.
const specs = ref<MetricSpecMeta[]>([])

// --------------------------------------------- threshold list: search + pager --
// Many-metric assets (scan-configured, 50+) used to render EVERY band row at
// once — a mile-long scroll the operator must page through blind. The list now
// carries a search box (matches key + description, case-insensitive) and a
// 10-rows-per-page pager. The row being edited always stays visible: filtering
// resets the page to one that contains it (editing a row you can't see is
// worse than a jump).
const PAGE_SIZE = 10
const search = ref('')
const page = ref(0)

/** filtered rows — key + description match, case-insensitive */
const filteredSpecs = computed<MetricSpecMeta[]>(() => {
  const q = search.value.trim().toLowerCase()
  if (!q) return specs.value
  return specs.value.filter((m) =>
    m.key.toLowerCase().includes(q)
    || (m.description || '').toLowerCase().includes(q))
})

const pageCount = computed(() => Math.max(1, Math.ceil(filteredSpecs.value.length / PAGE_SIZE)))
const pageRows = computed<MetricSpecMeta[]>(() =>
  filteredSpecs.value.slice(page.value * PAGE_SIZE, (page.value + 1) * PAGE_SIZE))

// page-bounds guard: shrinking result set (search typing, PATCH rebuild) must
// not leave the pager pointing past the last page
watch(pageCount, () => {
  if (page.value >= pageCount.value) page.value = pageCount.value - 1
})

// typing a search jumps back to page 0 (new result set starts at its head);
// if a row is mid-edit, land on the page containing it instead — the operator
// never loses the editor under a filter change
watch(search, () => {
  const i = editKey.value
    ? filteredSpecs.value.findIndex((m) => m.key === editKey.value)
    : -1
  page.value = i >= 0 ? Math.floor(i / PAGE_SIZE) : 0
})

// asset switch clears the search (rows belong to the old asset)
watch(() => props.assetId, (v, o) => {
  if (!v || v === o) return
  search.value = ''
  page.value = 0
})

const card = computed(() => rt.assetById(props.assetId))
const displayName = computed(() => detail.value?.name || card.value?.name || props.assetId)

/** live value + level per metric (marker on the band) — live tick → card */
const live = computed(() => rt.liveFor(props.assetId))
function currentValue(key: string): number | null {
  const m = live.value?.metrics?.find((x) => x.key === key)
  if (m) return typeof m.max === 'number' ? m.max : m.mean ?? null
  const v = card.value?.runtime?.latest_values?.[key]
  return typeof v === 'number' ? v : null
}
function currentLevel(key: string): string {
  return live.value?.metrics?.find((x) => x.key === key)?.level || ''
}

// ------------------------------------------------------------------ loads --
async function load(): Promise<void> {
  if (!props.assetId) return
  const mySeq = ++seq
  loading.value = true
  loadError.value = ''
  try {
    const d = await fetchAsset(props.assetId)
    if (mySeq !== seq) return
    detail.value = d
    // NEW objects + NEW array — MetricBand sees a fresh spec reference per row
    specs.value = (Array.isArray(d?.metrics) ? d.metrics : [])
      .map((m: MetricSpecMeta) => ({ ...m }))
  } catch (e) {
    if (mySeq !== seq) return
    loadError.value = apiMsg(e)
    detail.value = null
    specs.value = []
  } finally {
    if (mySeq === seq) loading.value = false
  }
}

onMounted(() => { load() })
watch(() => props.assetId, (v, o) => {
  if (!v || v === o) return
  detail.value = null
  specs.value = []
  resetEdit()
  load()
})
// mid-session re-PIN: retry a read that failed on the expired token
watch(() => rt.authEpoch, () => { if (loadError.value) load() })

// ------------------------------------------------- inline threshold editing --
type EditForm = ThresholdForm
const FIELDS = THRESHOLD_FIELDS
const FIELD_LABEL_KEY: Record<keyof EditForm, string> = {
  norm_min: 'asset.normMin', norm_max: 'asset.normMax',
  warn_min: 'asset.warnMin', warn_max: 'asset.warnMax',
  crit_min: 'asset.critMin', crit_max: 'asset.critMax',
}

const editKey = ref('')
const editForm = reactive<EditForm>({
  norm_min: '', norm_max: '', warn_min: '', warn_max: '', crit_min: '', crit_max: '',
})
const saving = ref(false)

function openEdit(m: MetricSpecMeta): void {
  editKey.value = m.key
  calibrationMode.value = false
  calibrationNote.value = ''
  for (const f of FIELDS) {
    const v = m[f]
    editForm[f] = typeof v === 'number' && Number.isFinite(v) ? String(v) : ''
  }
}

function resetEdit(): void {
  editKey.value = ''
  calibrationMode.value = false
  calibrationNote.value = ''
  calibrationNotice.value = ''
  for (const f of FIELDS) editForm[f] = ''
}

/** the spec currently being edited (fall back to the working list) */
const editSpec = computed<MetricSpecMeta | null>(() =>
  specs.value.find((m) => m.key === editKey.value) || null)

/** one field's parse: '' = keep current (null), else finite number | invalid */

/** per-field inline error (finite check is per-field) */
function fieldError(f: keyof EditForm): string {
  if (editKey.value && parseField(editForm[f]).kind === 'bad') {
    return t('asset.mustBeFinite', { field: t(FIELD_LABEL_KEY[f]) })
  }
  return ''
}

/** cross-field errors: band ordering + crit/warn overlap (merged with current
 * spec values for the fields left empty — the server validates the merge too,
 * but the engineer should see the reason BEFORE the round trip) */
const formError = computed<string>(() => {
  if (!editSpec.value) return ''
  const spec = editSpec.value
  const get = (f: keyof EditForm): number | null | 'bad' => {
    const p = parseField(editForm[f])
    if (p.kind === 'empty') {
      if (calibrationMode.value) return null
      const cur = spec[f]
      return typeof cur === 'number' && Number.isFinite(cur) ? cur : null
    }
    if (p.kind === 'bad') return 'bad'
    return p.v
  }
  const nm = get('norm_min'), nx = get('norm_max')
  const wm = get('warn_min'), wx = get('warn_max')
  const cm = get('crit_min'), cx = get('crit_max')
  if (nm === 'bad' || nx === 'bad' || wm === 'bad' || wx === 'bad' ||
      cm === 'bad' || cx === 'bad') return ''
  if (nm !== null && nx !== null && nm > nx) return t('asset.normOrder')
  if (wm !== null && wx !== null && wm > wx) return t('asset.warnOrder')
  if (cm !== null && cx !== null && cm > cx) return t('asset.critOrder')
  const inversion = findThresholdBandInversion({
    norm_min: nm,
    norm_max: nx,
    warn_min: wm,
    warn_max: wx,
    crit_min: cm,
    crit_max: cx,
  })
  if (inversion === 'warn') return t('asset.bandOverlap')
  if (inversion === 'normal') return t('asset.bandNormOverlap')
  return ''
})

const canSubmit = computed(() =>
  !!editKey.value && !saving.value &&
  FIELDS.every((f) => fieldError(f) === '') && formError.value === '')

async function saveEdit(): Promise<void> {
  if (!editKey.value || !props.assetId || saving.value) return
  // payload: only the touched fields (empty = keep current), mirroring the
  // old Assets.vue behavior and the server's partial-patch contract
  const body: ThresholdBands = calibrationMode.value ? { replace: true } : {}
  for (const f of FIELDS) {
    const p = parseField(editForm[f])
    if (p.kind === 'ok') body[f] = p.v
    else if (p.kind === 'empty' && calibrationMode.value) body[f] = null
  }
  if (!calibrationMode.value && !Object.keys(body).length) {
    toast(t('asset.noChangedValues'), 'warn')
    resetEdit()
    return
  }
  saving.value = true
  try {
    const r = await patchThresholds(props.assetId, editKey.value, body)
    const changed = r?.changed && Object.keys(r.changed).length
    if (changed) {
      toast(t('asset.thresholdUpdated', { key: editKey.value }))
      // CRITICAL: replace the spec OBJECTS (new references) so the bands —
      // MetricBand here AND MetricChart in 实时 — redraw without a data change.
      // The server returns the merged metric; prefer it over a re-fetch, and
      // refresh the store card so TabLive's spec source updates too.
      const merged: MetricSpecMeta | undefined = r?.metric
      specs.value = specs.value.map((m) =>
        m.key === editKey.value && merged ? { ...m, ...merged } : { ...m })
      syncStoreSpecs()
      await load()
      resetEdit()
    } else {
      toast(t('asset.noActualChange'), 'warn')
      resetEdit()
    }
  } catch (e) {
    // server-side rejection (race, config file unavailable) — surface inline
    toast(e instanceof Error ? t('asset.thresholdFailed', { msg: apiMsg(e) }) : t('asset.thresholdFailedPlain'), 'crit')
  } finally {
    saving.value = false
  }
}

/** push the new specs into the store card as a NEW array (TabLive reads
 * card.config.metrics; a mutation there wouldn't retrigger its chart watch).
 * The store's MetricSpec types `unit` as required — the theme's MetricSpecMeta
 * leaves it optional (specs come from several payload shapes), so the merge
 * keeps the card's existing unit as the fallback. */
function syncStoreSpecs(): void {
  const c = card.value
  if (!c) return
  const toStore = (m: MetricSpecMeta) => ({ ...m, unit: m.unit || '' })
  if (c.config?.metrics) c.config.metrics = specs.value.map(toStore)
  if (c.metrics) c.metrics = specs.value.map(toStore)
}

// ------------------------------------------------------ measured calibration --
// "按实测建议": ask the backend for a deterministic band suggestion derived
// from the asset's own snapshot history (p50/p95/std — no LLM). The suggestion
// PREFILLS the inline editor; nothing is applied until the engineer saves, so
// the confirmation step stays in human hands and the basis (basis stats) is
// shown next to the fields for review.
const calibrating = ref('')          // metric key currently fetching a suggestion
const calibrationNote = ref('')      // basis line rendered inside the editor
const calibrationMode = ref(false)
const calibrationNotice = ref('')

async function applySuggestion(m: MetricSpecMeta): Promise<void> {
  if (calibrating.value || !props.assetId) return
  calibrating.value = m.key
  calibrationNotice.value = ''
  if (editKey.value !== m.key) {
    editKey.value = m.key
    calibrationMode.value = false
    calibrationNote.value = ''
  }
  try {
    const s = await suggestCalibration(props.assetId, m.key)
    const d = (s as any)?.data ?? s
    if (!d?.sufficient) {
      calibrationNote.value = ''
      calibrationNotice.value = d?.reason
        ? t('asset.calibInsufficientSamples', { n: d.total_samples ?? 0, need: d.needed_samples ?? '—' })
        : t('asset.calibInsufficient', { n: d?.snapshots ?? 0, need: d?.needed ?? '—' })
      return
    }
    const form = d.suggest ? calibrationForm(d.suggest) : null
    if (!form) {
      calibrationNote.value = ''
      calibrationNotice.value = t('asset.calibNoValidCandidate')
      return
    }
    Object.assign(editForm, form)
    calibrationMode.value = true
    const b = d.basis
    calibrationNote.value = b
      ? t('asset.calibBasis', {
          n: d.total_samples ?? '—', p50: fmtNum(b.p50), p95: fmtNum(b.p95), std: fmtNum(b.std),
        })
      : ''
  } catch (e) {
    calibrationNote.value = ''
    toast(e instanceof Error ? t('asset.calibFailed', { msg: apiMsg(e) }) : t('asset.calibFailedPlain'), 'crit')
  } finally {
    calibrating.value = ''
  }
}

function fmtNum(v: number): string {
  return Math.abs(v) >= 100 ? v.toFixed(0) : String(Math.round(v * 1000) / 1000)
}

// --------------------------------------------------------- planned downtime --
const downtime = computed<DowntimeWindow[]>(() =>
  Array.isArray(detail.value?.downtime_windows) ? detail.value!.downtime_windows! : [])

// ----------------------------------------------------------------- feedback --
const feedback = ref('')
const feedbackSending = ref(false)
// operator signature — required on the HMI, remembered across the shift
// (shared localStorage key with AckDialog; one handover edit covers both)
const fbOperator = ref(loadOperator())
const fbOperatorClean = computed(() => cleanOperator(fbOperator.value))

async function submitFeedback(): Promise<void> {
  const note = feedback.value.trim()
  const op = fbOperatorClean.value
  if (!note || !op || feedbackSending.value) return
  feedbackSending.value = true
  try {
    await sendFeedback(props.assetId, note, op)
    saveOperator(op)
    toast(t('asset.feedbackSent'))
    feedback.value = ''
  } catch (e) {
    toast(e instanceof Error ? t('asset.feedbackFailed', { msg: apiMsg(e) }) : t('asset.feedbackFailedPlain'), 'crit')
  } finally {
    feedbackSending.value = false
  }
}
</script>

<template>
  <div class="ts">
    <!-- ─── profile + downtime ───────────────────────────────────────────── -->
    <div class="ts-left">
      <ObsPanel :title="$t('asset.profile')">
        <EmptyState v-if="loadError" :label="$t('asset.profileLoadFailed')" :hint="loadError" />
        <template v-else-if="detail">
          <div class="ts-profile">
            <div class="ts-cell ts-cell-wide">
              <span class="ts-k">{{ $t('asset.description') }}</span>
              <span class="ts-v">{{ detail.description || '—' }}</span>
            </div>
            <div class="ts-cell">
              <span class="ts-k">{{ $t('asset.sampleFreq') }}</span>
              <span class="ts-v mono">{{ detail.sample_freq_s ?? '—' }}s</span>
            </div>
            <div class="ts-cell">
              <span class="ts-k">{{ $t('asset.window') }}</span>
              <span class="ts-v mono">{{ detail.window_s ?? '—' }}s</span>
            </div>
            <div class="ts-cell">
              <span class="ts-k">{{ $t('scope.source') }}</span>
              <span class="ts-v">{{ detail.source_kind || '—' }}</span>
            </div>
            <div class="ts-cell">
              <span class="ts-k">{{ $t('asset.kindLabel') }}</span>
              <span class="ts-v">{{ detail.kind || '—' }}</span>
            </div>
          </div>
          <pre v-if="detail.asset_md" class="ts-asset-md mono">{{ detail.asset_md }}</pre>
        </template>
        <div v-else class="ts-skeleton skeleton" aria-hidden="true" />
      </ObsPanel>

      <!-- 计划停机窗 (display only — no edit affordance, copy stays honest) -->
      <ObsPanel :title="$t('asset.downtime')">
        <div v-if="downtime.length" class="ts-dt">
          <div v-for="(w, i) in downtime" :key="i" class="ts-dt-row mono">
            <span class="ts-dt-start">{{ (w.start || '—').replace('T', ' ').slice(0, 19) }}</span>
            <span class="ts-dt-arrow">→</span>
            <span class="ts-dt-end">{{ (w.end || '—').replace('T', ' ').slice(0, 19) }}</span>
          </div>
          <p class="ts-dt-note">{{ $t('asset.downtimeNote') }}</p>
        </div>
        <EmptyState v-else :label="$t('asset.noDowntime')" :hint="$t('asset.noDowntimeHint')" />
      </ObsPanel>

      <!-- ─── footer: 提交反馈 ──────────────────────────────────────────────── -->
      <ObsPanel :title="$t('asset.feedback')">
        <div class="ts-fb">
          <label class="ts-fb-op">
            <span class="ts-k">{{ $t('ack.operatorLabel') }}</span>
            <input
              v-model="fbOperator"
              type="text"
              class="ts-fb-op-input"
              :maxlength="OPERATOR_MAX"
              :placeholder="$t('ack.operatorPlaceholder')"
              autocomplete="off"
            />
          </label>
          <textarea
            v-model="feedback"
            class="ts-fb-input"
            rows="3"
            :placeholder="$t('asset.feedbackPlaceholder')"
            :maxlength="2000"
          />
          <div class="ts-fb-foot">
            <span class="ts-fb-hint mono">{{ feedback.trim().length }} / 2000</span>
            <button
              type="button"
              class="ts-fb-btn"
              :disabled="!feedback.trim() || !fbOperatorClean || feedbackSending"
              @click="submitFeedback"
            >
              <Send :size="13" :stroke-width="1.5" />
              <span>{{ feedbackSending ? $t('asset.feedbackSending') : $t('asset.feedback') }}</span>
            </button>
          </div>
        </div>
      </ObsPanel>
    </div>

    <!-- ─── thresholds: band + inline editor per metric ──────────────────── -->
    <div class="ts-right">
      <ObsPanel
        :title="$t('asset.thresholds')"
        :meta="specs.length !== filteredSpecs.length
          ? $t('asset.hitsOf', { n: filteredSpecs.length, total: specs.length })
          : specs.length ? $t('asset.itemsCount', { n: specs.length }) : undefined"
      >
        <EmptyState
          v-if="!loading && !specs.length"
          :label="$t('asset.noThresholds')"
          :hint="$t('asset.noThresholdsHint')"
        />
        <template v-else>
          <!-- search + pager: many-metric assets (50+) previously rendered all
               rows at once — a mile-long blind scroll. Search matches key +
               description; 10 rows per page; the editing row stays visible. -->
          <div class="ts-tools">
            <input
              v-model="search"
              class="ts-search"
              type="search"
              inputmode="search"
              :aria-label="$t('asset.searchMetrics')"
              :placeholder="$t('asset.searchPlaceholder', { n: specs.length })"
            >
            <button v-if="search" type="button" class="ts-search-clear"
              :aria-label="$t('asset.clearSearch')"
              @click="search = ''; page = 0"
            >×</button>
          </div>

          <EmptyState
            v-if="!filteredSpecs.length"
            :label="$t('asset.noMatch')"
            :hint="$t('asset.noMatchHint', { q: search.trim() })"
          />

          <div v-else class="ts-metrics">
            <div
              v-for="m in pageRows"
              :key="m.key"
              class="ts-metric"
              :class="{ 'ts-metric-open': editKey === m.key }"
            >
              <div class="ts-band-row">
                <MetricBand
                  :metric="m"
                  :value="currentValue(m.key)"
                  :level="currentLevel(m.key)"
                />
                <button
                  type="button"
                  class="ts-edit-btn"
                  :disabled="calibrating === m.key"
                  :title="$t('asset.calibTitle')"
                  @click="applySuggestion(m)"
                >
                  {{ calibrating === m.key ? $t('asset.calibLoading') : $t('asset.calibBtn') }}
                </button>
                <button
                  type="button"
                  class="ts-edit-btn"
                  @click="editKey === m.key ? resetEdit() : openEdit(m)"
                >
                  {{ editKey === m.key ? $t('asset.collapseEditor') : $t('common.edit') }}
                </button>
              </div>

              <!-- inline editor (client validation, errors inline) -->
              <div v-if="editKey === m.key" class="ts-editor">
                <div class="ts-fields">
                  <label v-for="f in FIELDS" :key="f" class="ts-field">
                    <span class="ts-field-label">{{ $t(FIELD_LABEL_KEY[f]) }}</span>
                    <input
                      v-model="editForm[f]"
                      class="ts-input mono"
                      type="number"
                      step="any"
                      inputmode="decimal"
                      :aria-label="`${m.key} ${$t(FIELD_LABEL_KEY[f])}`"
                      :placeholder="$t('asset.currentValue', { v: typeof m[f] === 'number' ? m[f] : $t('asset.unset') })"
                    >
                    <span v-if="fieldError(f)" class="ts-err">{{ fieldError(f) }}</span>
                  </label>
                </div>
                <p v-if="calibrationNotice" class="ts-rule" role="status">{{ calibrationNotice }}</p>
                <template v-if="calibrationMode">
                  <p class="ts-rule ts-calib-note">{{ $t('asset.calibReplaceNote') }}</p>
                  <p v-if="calibrationNote" class="ts-rule ts-calib-note mono">{{ calibrationNote }}</p>
                </template>
                <p class="ts-rule">{{ $t(calibrationMode ? 'asset.calibRuleNote' : 'asset.ruleNote') }}</p>
                <p v-if="formError" class="ts-err ts-err-form" role="alert">{{ formError }}</p>
                <div class="ts-editor-foot">
                  <button type="button" class="ts-btn" @click="resetEdit">{{ $t('common.cancel') }}</button>
                  <button
                    type="button"
                    class="ts-btn ts-btn-primary"
                    :disabled="!canSubmit"
                    @click="saveEdit"
                  >{{ saving ? $t('asset.saving') : $t('common.save') }}</button>
                </div>
              </div>
            </div>

            <!-- pager: 10 rows per page; hidden when one page fits all -->
            <div v-if="pageCount > 1" class="ts-pager mono">
              <span class="ts-pager-count">
                {{ $t('asset.pagerTotal', { page: page + 1, total: pageCount, n: filteredSpecs.length }) }}
              </span>
              <span class="ts-pager-spacer" />
              <button
                type="button"
                class="ts-pager-btn"
                :disabled="page <= 0"
                @click="page--"
              >{{ $t('asset.prevPage') }}</button>
              <button
                type="button"
                class="ts-pager-btn"
                :disabled="page >= pageCount - 1"
                @click="page++"
              >{{ $t('asset.nextPage') }}</button>
            </div>
          </div>
        </template>
      </ObsPanel>
    </div>
  </div>
</template>

<style scoped>
.ts {
  display: grid;
  grid-template-columns: minmax(280px, 1fr) minmax(0, 1.4fr);
  gap: 14px;
  align-items: start;
}
.ts-left, .ts-right { display: flex; flex-direction: column; gap: 14px; min-width: 0; }

/* ── profile hairline grid ── */
.ts-profile { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); }
.ts-cell { display: flex; flex-direction: column; gap: 3px; padding: 10px 14px;
  border-bottom: 1px solid var(--line); border-right: 1px solid var(--line); min-width: 0; }
.ts-cell-wide { grid-column: 1 / -1; border-right: 0; }
.ts-cell:nth-last-child(-n+1) { border-bottom: 0; }
.ts-k { font-size: var(--fs-meta); letter-spacing: .06em; color: var(--tx-dim); }
.ts-v { font-size: var(--fs-emphasis); color: var(--tx-hi); overflow-wrap: anywhere; }
.ts-asset-md { margin: 0; padding: 10px 14px; font-size: var(--fs-body); line-height: 1.65;
  color: var(--tx-dim); white-space: pre-wrap; max-height: 260px; overflow-y: auto;
  border-top: 1px solid var(--line); }
.ts-skeleton { height: 120px; }

/* ── downtime rows ── */
.ts-dt { padding: 4px 0; }
.ts-dt-row { display: flex; align-items: center; gap: 10px; padding: 7px 14px;
  border-bottom: 1px solid var(--line); font-size: var(--fs-body); color: var(--tx);
  font-variant-numeric: tabular-nums; }
.ts-dt-row:last-of-type { border-bottom: 0; }
.ts-dt-arrow { color: var(--tx-dim); }
.ts-dt-note { margin: 8px 14px 10px; font-size: var(--fs-body); color: var(--tx-dim); }

/* ── feedback ── */
.ts-fb { padding: 12px 14px; display: flex; flex-direction: column; gap: 8px; }
.ts-fb-op { display: flex; align-items: center; gap: 8px; }
.ts-fb-op-input {
  flex: 1; background: var(--bg2); border: 1px solid var(--line-2);
  border-radius: var(--r-m); color: var(--tx-hi); font-size: 12px;
  font-family: inherit; padding: 7px 12px;
  box-shadow: inset 0 1px 2px rgba(2, 6, 12, 0.35);
  transition: border-color .15s var(--ease-out), box-shadow .2s var(--ease-out);
}
.ts-fb-op-input:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.ts-fb-op-input::placeholder { color: var(--tx-dim); }
.ts-fb-input {
  width: 100%; background: var(--bg2); border: 1px solid var(--line-2);
  border-radius: var(--r-m); color: var(--tx-hi); font-size: 12px;
  font-family: inherit; padding: 9px 12px; resize: vertical; min-height: 64px;
  box-shadow: inset 0 1px 2px rgba(2, 6, 12, 0.35);
  transition: border-color .15s var(--ease-out), box-shadow .2s var(--ease-out);
}
.ts-fb-input:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.ts-fb-input::placeholder { color: var(--tx-dim); }
.ts-fb-foot { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.ts-fb-hint { font-size: var(--fs-meta); color: var(--tx-dim); }
.ts-fb-btn {
  display: inline-flex; align-items: center; gap: 7px;
  border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: 12px; padding: 7px 16px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; transition: var(--motion);
}
.ts-fb-btn:hover:not(:disabled) { border-color: var(--cyan-dim); color: var(--tx-hi); }
.ts-fb-btn:active:not(:disabled) { transform: scale(0.96); }
.ts-fb-btn:disabled { opacity: .55; cursor: default; transform: none; }

/* ── metrics + bands ── */
.ts-metrics { display: flex; flex-direction: column; gap: 8px; padding: 10px; }

/* search row: input + clear affordance; pager mirrors the 概览 pager's look
   (count left, prev/next right) — same interaction language as TabLive */
.ts-tools { position: relative; display: flex; align-items: center;
  border: 1px solid var(--line); border-radius: var(--r-pill);
  background: var(--bg2); margin: 10px 10px 0; overflow: hidden;
  box-shadow: inset 0 1px 2px rgba(2, 6, 12, 0.4); }
.ts-search { flex: 1; background: none; border: none; color: var(--tx-hi);
  font-size: 12px; padding: 9px 32px 9px 14px; min-height: 36px;
  font-family: inherit; }
.ts-search:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: -2px; }
.ts-search::placeholder { color: var(--tx-dim); }
.ts-search::-webkit-search-cancel-button { display: none; }   /* we render ✕ ourselves */
.ts-search-clear { position: absolute; right: 8px; font-size: var(--fs-emphasis);
  color: var(--tx-dim); cursor: pointer; padding: 4px 8px; min-width: 34px; min-height: 34px;
  border: 0; border-radius: var(--r-pill); background: none; }
.ts-search-clear:hover { color: var(--tx-hi); }

.ts-pager { display: flex; align-items: center; gap: 10px; padding: 8px 4px 2px;
  font-size: var(--fs-meta); color: var(--tx-dim); }
.ts-pager-count { letter-spacing: .04em; }
.ts-pager-spacer { flex: 1; }
.ts-pager-btn { border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); padding: 4px 12px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; letter-spacing: .04em; transition: var(--motion); }
.ts-pager-btn:hover:not(:disabled) { border-color: var(--cyan-dim); color: var(--tx-hi); }
.ts-pager-btn:disabled { opacity: .45; cursor: default; transform: none; }

.ts-metric { padding: 12px 14px; border-radius: var(--r-m); transition: var(--motion); }
.ts-metric:hover { background: var(--bg2); }
.ts-metric:last-of-type { border-bottom: 0; }
.ts-metric-open { background: var(--bg2); box-shadow: var(--shadow-sm); }
.ts-band-row { display: flex; align-items: flex-start; gap: 12px; }
.ts-band-row > :first-child { flex: 1; min-width: 0; }
.ts-edit-btn {
  border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); padding: 5px 14px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; flex-shrink: 0; transition: var(--motion); }
.ts-edit-btn:hover { border-color: var(--cyan-dim); color: var(--tx-hi); }
.ts-edit-btn:active { transform: scale(0.96); }

/* editor: inline under the band; errors immediate */
.ts-editor { margin-top: 12px; border-top: 1px solid var(--line); padding-top: 10px; }
.ts-fields { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 8px 14px; }
.ts-field { display: flex; flex-direction: column; gap: 4px; }
.ts-field-label { font-size: var(--fs-meta); color: var(--tx-dim); letter-spacing: .06em; }
.ts-input {
  width: 100%; background: var(--bg1); border: 1px solid var(--line-2);
  border-radius: var(--r-m); color: var(--tx-hi); font-size: 12px; padding: 7px 11px;
  min-height: 36px; box-shadow: inset 0 1px 2px rgba(2, 6, 12, 0.3);
  transition: border-color .15s var(--ease-out), box-shadow .2s var(--ease-out);
}
.ts-input:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.ts-err { font-size: var(--fs-body); color: var(--warn); line-height: 1.4; }
.ts-err-form { margin: 8px 0 0; }
.ts-rule { margin: 10px 0 0; font-size: var(--fs-body); color: var(--tx-dim); line-height: 1.5; }
.ts-calib-note { color: var(--cyan); }
.ts-editor-foot { display: flex; justify-content: flex-end; gap: 8px; margin-top: 10px; }
.ts-btn {
  border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); padding: 6px 16px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; transition: var(--motion);
}
.ts-btn:hover:not(:disabled) { border-color: var(--cyan-dim); color: var(--tx-hi); }
.ts-btn:active:not(:disabled) { transform: scale(0.96); }
.ts-btn:disabled { opacity: .5; cursor: default; transform: none; }
.ts-btn-primary { color: var(--cyan); }
.ts-btn-primary:hover:not(:disabled) { color: var(--cyan); }

/* breakpoint: settings-tab form collapse (999.98px — this tab only; kept
   distinct from the project-wide tablet 899.98px by measured layout need) */
@media (max-width: 999.98px) {
  .ts { grid-template-columns: 1fr; }
}
</style>

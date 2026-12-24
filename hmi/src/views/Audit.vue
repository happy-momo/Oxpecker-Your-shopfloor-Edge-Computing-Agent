<script setup lang="ts">
// Audit — the 审计页 (spec §5.5): asset selector + KIND filter chips (fix bug
// C — the old page filtered by OUTCOME, so "确认" was unreachable; the ledger
// is keyed by what happened: run_once/monitor/deep_report/learn/qa/ack/
// run_now/threshold_edit/serve_start) + outcome-colored table (时间/kind/
// outcome/actor/reason/elapsed/window_end) + gap-day rows + `before`-cursor
// loadMore + CSV export (authenticated downloadFile).
//
// The backend enumerates kinds via log_run_event callers; the chip list is the
// vocabulary the ledger actually contains (verified against the demo ledger:
// run_once/ack/qa), with unknown kinds appearing under 其他 rather than being
// hidden — an auditor must see everything the ledger holds.
//
// Gap days: every calendar day from the earliest loaded row to today with no
// rows at all is marked 该日无记录 (traceability: a missing report day must be
// visible, not silently absent — carried over from the old Runlog.vue).
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Download, RefreshCw } from '@lucide/vue'
import {
  SelectContent, SelectItem, SelectItemText, SelectRoot, SelectTrigger,
  SelectValue, SelectViewport,
} from 'reka-ui'
import { downloadRunlog, fetchRunlog } from '../api'
import { apiMsg } from '../i18n/apiMsg'
import { useRuntime } from '../stores/runtime'
import { toast } from '../stores/toast'
import ObsPanel from '../components/ObsPanel.vue'
import EmptyState from '../components/EmptyState.vue'
import { createRequestSequence } from '../utils/requestSequence'

const rt = useRuntime()
const { t, locale } = useI18n()

// ------------------------------------------------------------------ state --
interface RunlogRow {
  asset_id?: string
  date?: string
  kind: string
  outcome: string
  reason?: string
  detail?: string
  timestamp?: string
  actor?: string
  elapsed_s?: number | null
  window_end?: string
}

const assetId = ref('')
// dropdown filter: name/ID substring search so large fleets stay navigable
const assetFilter = ref('')
const filterableAssets = computed(() =>
  rt.assets.filter((a) => {
    const q = assetFilter.value.trim().toLowerCase()
    if (!q) return true
    return a.name.toLowerCase().includes(q) || a.asset_id.toLowerCase().includes(q)
  }))
const rows = ref<RunlogRow[]>([])
const loading = ref(false)
const loadingMore = ref(false)
const loadError = ref('')
const nextBefore = ref<string | null>(null)
const total = ref<number | null>(null)
function readKind(): string {
  try {
    return localStorage.getItem('ea_audit_kind') || ''
  } catch {
    return ''
  }
}
function saveKind(v: string): void {
  try {
    localStorage.setItem('ea_audit_kind', v || '')
  } catch {
    // storage-disabled/private mode keeps the filter only for this session
  }
}

const fKind = ref(readKind())
watch(fKind, saveKind)

const KINDS: Array<{ value: string; labelKey: string }> = [
  { value: 'run_once', labelKey: 'audit.kinds.run_once' },
  { value: 'monitor', labelKey: 'audit.kinds.monitor' },
  { value: 'deep_report', labelKey: 'audit.kinds.deep_report' },
  { value: 'learn', labelKey: 'audit.kinds.learn' },
  { value: 'qa', labelKey: 'audit.kinds.qa' },
  { value: 'ack', labelKey: 'audit.kinds.ack' },
  { value: 'run_now', labelKey: 'audit.kinds.run_now' },
  { value: 'threshold_edit', labelKey: 'audit.kinds.threshold_edit' },
  { value: 'serve_start', labelKey: 'audit.kinds.serve_start' },
]

/** kind chips WITH counts over the loaded rows (mono); 其他 catches unknowns */
const kindCounts = computed<Record<string, number>>(() => {
  const out: Record<string, number> = {}
  for (const k of KINDS) out[k.value] = 0
  out._other = 0
  for (const r of rows.value) {
    if (r.kind in out) out[r.kind]++
    else out._other++
  }
  return out
})

const filtered = computed<RunlogRow[]>(() => {
  if (!fKind.value) return rows.value
  if (fKind.value === '_other')
    return rows.value.filter((r) => !KINDS.some((k) => k.value === r.kind))
  return rows.value.filter((r) => r.kind === fKind.value)
})

// ------------------------------------------------------------------ paging --
// 25 rows per page, client-side over the loaded window. The backend `before`
// cursor stays: advancing past the LAST loaded page auto-fetches the next
// batch, so paging feels continuous instead of hitting a dead wall.
const PAGE_SIZE = 25
const page = ref(0)

const pageCount = computed(() => Math.max(1, Math.ceil(filtered.value.length / PAGE_SIZE)))
const pageRows = computed(() =>
  filtered.value.slice(page.value * PAGE_SIZE, (page.value + 1) * PAGE_SIZE))

/** true when a further page could exist: either more loaded rows, or the
 *  server still holds older ones beyond the cursor */
const canNext = computed(() =>
  page.value + 1 < pageCount.value || (!!nextBefore.value && !loading.value))

// page-bounds guard: a kind-filter switch or a fresh load must not strand the
// pager past the last page
watch(pageCount, () => {
  if (page.value >= pageCount.value) page.value = pageCount.value - 1
})
watch(fKind, () => { page.value = 0 })

/** next page; transparently fetches the next cursor batch when paging past
 *  the loaded window. Advances only when the fetch actually grew it. */
async function goNextPage(): Promise<void> {
  if (loadingMore.value || loading.value) return
  if (page.value + 1 < pageCount.value) { page.value += 1; return }
  if (!nextBefore.value) return
  const before = filtered.value.length
  await loadMore()
  if (filtered.value.length > before) page.value += 1
}

/** success-rate chip over the filtered set (spec: 成功率 chip) */
const okRate = computed<number | null>(() => {
  const n = filtered.value.length
  if (!n) return null
  return Math.round((filtered.value.filter((r) => r.outcome === 'ok').length / n) * 100)
})

// ------------------------------------------------------------------ loads --
// sequence guard: a slow response for asset A must never land in asset B's
// ledger (watch(assetId) can fire while a previous request is in flight)
const loadSequence = createRequestSequence()
async function load(): Promise<void> {
  const mySeq = loadSequence.next()
  const asset = assetId.value
  if (!asset) return
  loading.value = true
  loadError.value = ''
  rows.value = []
  nextBefore.value = null
  total.value = null
  try {
    const d = await fetchRunlog(asset, undefined, 300)
    if (!loadSequence.isCurrent(mySeq) || asset !== assetId.value) return
    rows.value = (d?.rows || []) as RunlogRow[]
    nextBefore.value = d?.next_before ?? null
    total.value = typeof d?.total === 'number' ? d.total : null
  } catch (e) {
    if (!loadSequence.isCurrent(mySeq)) return
    // failed READ ≠ empty ledger: "no rows" and "can't read rows" mean
    // opposite things to an auditor (carried over from the old Runlog.vue)
    loadError.value = apiMsg(e)
  } finally {
    if (loadSequence.isCurrent(mySeq)) loading.value = false
  }
}

async function loadMore(): Promise<void> {
  const mySeq = loadSequence.current()
  const asset = assetId.value
  if (!asset || !nextBefore.value || loadingMore.value) return
  loadingMore.value = true
  try {
    const d = await fetchRunlog(asset, Number(nextBefore.value), 300)
    if (!loadSequence.isCurrent(mySeq) || asset !== assetId.value) return
    const older = (d?.rows || []) as RunlogRow[]
    rows.value = rows.value.concat(older)
    nextBefore.value = d?.next_before ?? null
  } catch (e) {
    if (loadSequence.isCurrent(mySeq)) {
      toast(e instanceof Error ? t('audit.loadMoreFailed', { msg: apiMsg(e) }) : t('audit.loadMoreFailedPlain'), 'crit')
    }
  } finally {
    if (loadSequence.isCurrent(mySeq)) loadingMore.value = false
  }
}

async function exportCsv(): Promise<void> {
  if (!assetId.value) return
  try {
    await downloadRunlog(assetId.value)
    toast(t('audit.csvStarted'))
  } catch (e) {
    toast(e instanceof Error ? t('audit.exportFailed', { msg: apiMsg(e) }) : t('audit.exportFailedPlain'), 'crit')
  }
}

onMounted(() => {
  if (!assetId.value && rt.assets.length) assetId.value = rt.assets[0].asset_id
  load()
})
watch(assetId, () => { load() })
// a mid-session re-PIN restores the token — retry a read that failed on the
// expired one instead of stranding the auditor on "未授权" with a manual retry
watch(() => rt.authEpoch, () => { if (loadError.value) load() })
// The shell's loadOverview can resolve AFTER this view mounts (direct /audit
// navigation after PIN): without this watch assetId stayed '' forever and both
// refresh and CSV export stayed disabled with no selector to recover.
watch(() => rt.assets.length, (n) => {
  if (!assetId.value && n) assetId.value = rt.assets[0].asset_id
})

// -------------------------------------------------------------- appearance --
function fmtTime(r: RunlogRow): string {
  const iso = r.timestamp || ''
  const t = iso ? new Date(iso).getTime() : NaN
  if (!Number.isFinite(t)) return iso || '—'
  const d = new Date(t)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

const OUTCOME_META: Record<string, { labelKey: string; color: string }> = {
  ok: { labelKey: 'audit.outcomes.ok', color: 'var(--ok)' },
  no_data: { labelKey: 'audit.outcomes.no_data', color: 'var(--warn)' },
  gated: { labelKey: 'audit.outcomes.gated', color: 'var(--stale)' },
  provider_failed: { labelKey: 'audit.outcomes.provider_failed', color: 'var(--crit)' },
  exception: { labelKey: 'audit.outcomes.exception', color: 'var(--crit)' },
}
function outcomeOf(o: string): { label: string; color: string } {
  const m = OUTCOME_META[o]
  return m ? { label: t(m.labelKey), color: m.color } : { label: o || '—', color: 'var(--tx-dim)' }
}

function kindLabel(k: string): string {
  const hit = KINDS.find((x) => x.value === k)
  return hit ? t(hit.labelKey) : k || '—'
}

function fmtElapsed(v: number | null | undefined): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—'
  if (v < 1) return `${Math.round(v * 1000)}ms`
  if (v < 60) return `${v.toFixed(1)}s`
  return `${Math.floor(v / 60)}m${Math.round(v % 60)}s`
}

function fmtWindow(w: string): string {
  if (!w) return '—'
  const t = new Date(w).getTime()
  if (!Number.isFinite(t)) return w
  const d = new Date(t)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

/** gap days: calendar days from the earliest loaded row to today with no rows */
const gapDays = computed<string[]>(() => {
  if (!filtered.value.length) return []
  const dates = new Set(filtered.value.map((r) => r.date).filter(Boolean))
  const parsed = [...dates]
    .map((d) => new Date(`${d}T00:00:00`))
    .filter((d) => !Number.isNaN(d.getTime()))
  if (!parsed.length) return []
  const min = new Date(Math.min(...parsed.map((d) => d.getTime())))
  const today = new Date()
  const gaps: string[] = []
  const cur = new Date(min)
  while (cur <= today && gaps.length < 60) {
    const iso = cur.toISOString().slice(0, 10)
    if (!dates.has(iso)) gaps.push(iso)
    cur.setDate(cur.getDate() + 1)
  }
  return gaps
})
</script>

<template>
  <div class="page au-page">
    <!-- ─── selector + kind chips + actions ──────────────────────────────── -->
    <div class="au-top">
      <!-- asset selector: the header comment always promised one, but the
           page shipped hard-wired to assets[0] — every other asset's ledger
           was unreachable from the UI (live-journey regression) -->
      <div class="au-asset">
        <SelectRoot :key="'audit-' + locale" v-model="assetId" @update:open="(o: boolean) => { if (o) assetFilter = '' }">
          <SelectTrigger class="au-sel" :aria-label="$t('audit.asset')">
            <SelectValue :placeholder="rt.assetById(assetId)?.name || assetId || $t('audit.asset')" />
          </SelectTrigger>
          <SelectContent class="au-pop" position="popper" :side-offset="4">
            <!-- stopPropagation shields the filter input from reka's typeahead
                 nav — but Escape must REACH reka to close the popup, so only
                 swallow non-Escape keys -->
            <div
              class="au-pop-filter"
              @keydown="(e: KeyboardEvent) => { if (e.key !== 'Escape') e.stopPropagation() }"
            >
              <input
                v-model="assetFilter"
                class="au-pop-filter-input"
                type="search"
                inputmode="search"
                :aria-label="$t('asset.filterAssets')"
                :placeholder="$t('asset.filterPlaceholder', { n: rt.assets.length })"
              >
              <button
                v-if="assetFilter" type="button"
                class="au-pop-filter-clear"
                :aria-label="$t('asset.clearFilter')"
                @click="assetFilter = ''"
              >×</button>
            </div>
            <SelectViewport class="au-pop-viewport">
              <SelectItem
                v-for="a in filterableAssets" :key="a.asset_id"
                :value="a.asset_id" class="au-pop-item"
              >
                <SelectItemText>{{ a.name }}</SelectItemText>
              </SelectItem>
              <div v-if="!filterableAssets.length" class="au-pop-no-match">{{ $t('asset.noAssetsMatch', { q: assetFilter.trim() }) }}</div>
            </SelectViewport>
          </SelectContent>
        </SelectRoot>
      </div>
      <div class="au-chips">
        <button
          v-for="k in KINDS"
          :key="k.value"
          type="button"
          class="au-chip"
          :class="{ 'au-chip-on': fKind === k.value, 'au-chip-zero': !kindCounts[k.value] }"
          :aria-pressed="fKind === k.value"
          @click="fKind = fKind === k.value ? '' : k.value"
        >
          <span class="au-chip-label">{{ $t(k.labelKey) }}</span>
          <span class="au-chip-n mono">{{ kindCounts[k.value] || 0 }}</span>
        </button>
        <button
          v-if="kindCounts._other"
          type="button"
          class="au-chip"
          :class="{ 'au-chip-on': fKind === '_other' }"
          :aria-pressed="fKind === '_other'"
          @click="fKind = fKind === '_other' ? '' : '_other'"
        >
          <span class="au-chip-label">{{ $t('audit.other') }}</span>
          <span class="au-chip-n mono">{{ kindCounts._other }}</span>
        </button>
      </div>

      <div class="au-actions">
        <span class="au-rate mono" :class="{ 'au-rate-hidden': okRate === null }">
          {{ okRate === null ? '' : $t('audit.okRate', { n: okRate }) }}
        </span>
        <button
          type="button"
          class="au-btn"
          :disabled="!assetId || loading"
          :aria-label="$t('audit.refresh')"
          @click="load"
        >
          <RefreshCw :size="13" :stroke-width="1.5" :class="{ 'au-spin': loading }" />
        </button>
        <button
          type="button"
          class="au-btn au-btn-labeled"
          :disabled="!assetId"
          @click="exportCsv"
        >
          <Download :size="13" :stroke-width="1.5" />
          <span>{{ $t('audit.exportCsv') }}</span>
        </button>
      </div>
    </div>

    <!-- ─── table ────────────────────────────────────────────────────────── -->
    <ObsPanel
      :title="$t('audit.title')"
      :meta="rt.assetById(assetId)?.name || assetId"
    >
      <EmptyState
        v-if="loadError"
        :label="$t('audit.loadFailed')"
        :hint="loadError"
      >
        <button type="button" class="au-retry" @click="load()">{{ $t('common.retry') }}</button>
      </EmptyState>

      <EmptyState
        v-else-if="!loading && !rows.length"
        :label="$t('audit.empty')"
        :hint="$t('audit.emptyHint')"
      />

      <template v-else>
        <div class="au-table-wrap" role="region" :aria-label="$t('audit.title')" tabindex="0">
          <table class="au-table">
          <thead>
            <tr>
              <th class="au-mono">{{ $t('audit.time') }}</th>
              <th>{{ $t('audit.kind') }}</th>
              <th>{{ $t('audit.outcome') }}</th>
              <th>{{ $t('audit.actor') }}</th>
              <th>{{ $t('audit.reason') }}</th>
              <th class="au-mono au-num">{{ $t('audit.elapsed') }}</th>
              <th class="au-mono">{{ $t('audit.windowEnd') }}</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="r in pageRows" :key="`${r.timestamp}-${r.kind}-${r.outcome}`">
              <tr class="au-row">
                <td class="au-mono">{{ fmtTime(r) }}</td>
                <td><span class="au-kind">{{ kindLabel(r.kind) }}</span></td>
                <td>
                  <span class="au-outcome" :style="{ color: outcomeOf(r.outcome).color }">
                    {{ outcomeOf(r.outcome).label }}
                  </span>
                </td>
                <td class="au-dim">{{ r.actor || '—' }}</td>
                <td class="au-reason" :title="r.detail || r.reason || ''">
                  {{ r.reason || r.detail || '—' }}
                </td>
                <td class="au-mono au-num">{{ fmtElapsed(r.elapsed_s) }}</td>
                <td class="au-mono">{{ fmtWindow(r.window_end || '') }}</td>
              </tr>
            </template>
          </tbody>
        </table>
        </div>

        <!-- gap days render as their own rows (spec §5.5 缺口日行) -->
        <div v-if="gapDays.length" class="au-gaps">
          <span class="au-gap-title">{{ $t('audit.gapTitle') }}</span>
          <span v-for="g in gapDays" :key="g" class="au-gap mono">{{ g }}</span>
        </div>

        <div class="au-foot">
          <span class="au-count mono">
            {{ $t('asset.pagerTotal', { page: page + 1, total: pageCount, n: filtered.length }) }}<template v-if="total !== null"> · {{ $t('audit.totalCount', { n: total }) }}</template>
          </span>
          <div class="au-pager">
            <button
              type="button"
              class="au-btn"
              :disabled="page <= 0 || loading"
              @click="page--"
            >{{ $t('asset.prevPage') }}</button>
            <button
              type="button"
              class="au-btn"
              :disabled="!canNext || loadingMore"
              @click="goNextPage"
            >{{ loadingMore ? $t('common.loading') : $t('asset.nextPage') }}</button>
          </div>
        </div>
      </template>
    </ObsPanel>
  </div>
</template>

<style scoped>
.au-page { display: flex; flex-direction: column; gap: 14px; padding: 16px 18px;
  min-height: 0; flex: 1; overflow: hidden auto; }

.au-top { display: grid; grid-template-columns: 180px minmax(0, 1fr) auto;
  align-items: start; gap: 12px; }
.au-asset { min-width: 0; }
.au-sel { display: inline-flex; align-items: center; gap: 8px;
  border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx-hi);
  font-size: var(--fs-body); padding: 6px 12px; border-radius: var(--r-pill); cursor: pointer;
  height: 34px; width: 100%; min-width: 0;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  transition: var(--motion); }
.au-sel:hover { border-color: var(--cyan-dim); }
.au-sel:active { transform: scale(0.98); }
.au-sel:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
/* the popper popup AND its slot children live in the global block at the
   bottom of this file — see the comment there. Reka renders these elements
   through its own components (SelectViewport etc.), so scoped data-v attrs
   are not guaranteed on any of them. */
.au-chips { display: flex; gap: 6px; flex-wrap: wrap; }
.au-chip { display: inline-flex; align-items: center; gap: 7px;
  border: 1px solid var(--line); background: var(--bg1);
  border-radius: var(--r-pill); padding: 5px 11px; cursor: pointer; min-height: 32px;
  transition: var(--motion); }
.au-chip:hover { border-color: var(--line-2);
  box-shadow: var(--shadow-sm); }
.au-chip:active { transform: scale(0.96); }
.au-chip-on { border-color: var(--cyan-dim); background: var(--bg2);
  box-shadow: inset 0 0 0 1px var(--cyan-dim); }
.au-chip-zero { opacity: .5; }
.au-chip-label { font-size: var(--fs-body); color: var(--tx-dim); }
.au-chip-n { font-size: 12px; color: var(--tx-hi); font-variant-numeric: tabular-nums; }
.au-chip-n { width: 3ch; text-align: right; }

.au-actions { display: flex; align-items: center; gap: 8px; margin-left: auto; flex-shrink: 0; }
.au-rate { width: 12ch; flex-shrink: 0; font-size: 11px; color: var(--cyan); font-variant-numeric: tabular-nums; }
.au-rate-hidden { visibility: hidden; }
.au-btn { display: inline-flex; align-items: center; gap: 7px;
  border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); padding: 6px 12px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; white-space: nowrap; transition: var(--motion); }
.au-btn-labeled { width: 120px; justify-content: center; }
.au-btn:hover:not(:disabled) { border-color: var(--cyan-dim); color: var(--tx-hi); }
.au-btn:active:not(:disabled) { transform: scale(0.96); }
.au-btn:disabled { opacity: .45; cursor: default; transform: none; }
.au-spin { animation: au-rot 1s linear infinite; }
@keyframes au-rot { to { transform: rotate(360deg); } }

/* table */
.au-table-wrap { max-width: 100%; overflow-x: auto; }
.au-table-wrap:focus-visible { outline-offset: -2px; }
.au-table { width: 100%; min-width: 720px; border-collapse: separate;
  border-spacing: 0 4px; font-size: var(--fs-body); }
.au-table th { text-align: left; padding: 6px 10px;
  color: var(--tx-dim); font-size: var(--fs-meta);
  font-weight: 600; letter-spacing: .08em; white-space: nowrap; }
.au-mono { font-family: var(--font-mono); font-variant-numeric: tabular-nums; }
.au-num { text-align: right; }
.au-row { border-radius: var(--r-m); transition: var(--motion); }
.au-row:hover { background: var(--bg2);
  box-shadow: var(--shadow-sm); }
.au-row td { padding: 7px 10px; color: var(--tx); vertical-align: top; }
.au-row td:first-child { border-radius: var(--r-m) 0 0 var(--r-m); }
.au-row td:last-child { border-radius: 0 var(--r-m) var(--r-m) 0; }
.au-kind { font-size: var(--fs-body); color: var(--tx-hi); }
.au-outcome { font-size: var(--fs-body); letter-spacing: .04em; }
.au-dim { color: var(--tx-dim); font-size: var(--fs-body); }
.au-reason { max-width: 280px; overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; font-size: var(--fs-body); color: var(--tx-dim); }

/* gap days */
.au-gaps { display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 10px 12px; }
.au-gap-title { font-size: var(--fs-body); color: var(--warn); }
.au-gap { font-size: var(--fs-meta); color: var(--tx-dim); border: 1px solid var(--line-2);
  border-radius: var(--r-pill); padding: 1px 8px; }

.au-foot { display: flex; align-items: center; justify-content: space-between;
  gap: 10px; padding: 8px 4px 2px; flex-wrap: wrap; }
.au-count { font-size: var(--fs-meta); color: var(--tx-dim); }
.au-pager { display: flex; align-items: center; gap: 8px; }

/* breakpoint: tablet→stack (project-wide 899.98px; phone grid = 699.98px,
   detail-tab side rail = 1099.98px; do not invent new widths) */
@media (max-width: 899.98px) {
  .au-table th, .au-row td { padding: 7px 8px; }
  .au-reason { max-width: 180px; }
}
@media (max-width: 699.98px) {
  .au-top { grid-template-columns: minmax(0, 1fr); }
  .au-asset { width: 180px; }
  .au-sel { width: 100%; }
  .au-actions { justify-self: end; }
}
</style>

<style>
/* ── popper container: GLOBAL block, scoped cannot reach it ──────────────
   reka teleports SelectContent to <body>, OUTSIDE this component's template
   — Vue scoped styles compile to `.au-pop[data-v-xxx]` and the teleported
   root carries no data-v attribute, so a scoped .au-pop rule NEVER matched
   (the popup rendered unstyled = transparent). Slot children (filter row /
   viewport / items) come from OUR template and keep their data-v attrs, so
   scoped styles DO reach those — only the container needs the global block. */
.au-pop {
  border: 1px solid var(--line-2);
  background: var(--bg1);
  border-radius: var(--r-m);
  z-index: 70;
  box-shadow: var(--shadow-md);
  overflow: hidden;
  /* opacity-only entrance: reka positions poppers via an inline transform —
     a CSS transform animation would override it and make the popup jump */
  animation: au-pop-in var(--dur-1) var(--ease-out);
}
@keyframes au-pop-in { from { opacity: 0; } to { opacity: 1; } }
.au-pop-filter { position: relative; display: flex; align-items: center;
  border-bottom: 1px solid var(--line); }
.au-pop-filter-input { flex: 1; background: none; border: 0; color: var(--tx-hi);
  font-size: var(--fs-body); font-family: inherit; padding: 9px 28px 9px 12px;
  min-height: 36px; }
.au-pop-filter-input:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: -2px; }
.au-pop-filter-input::placeholder { color: var(--tx-dim); }
.au-pop-filter-input::-webkit-search-cancel-button { display: none; }
.au-pop-filter-clear { position: absolute; right: 4px; font-size: var(--fs-emphasis);
  color: var(--tx-dim); cursor: pointer; padding: 4px 8px; min-width: 30px; min-height: 30px;
  border: 0; border-radius: var(--r-pill); background: none; }
.au-pop-filter-clear:hover { color: var(--tx-hi); background: var(--bg2); }
.au-pop-viewport { max-height: 260px; overflow-y: auto; overscroll-behavior: contain; }
.au-pop-no-match { padding: 14px 12px; font-size: var(--fs-body); color: var(--tx-dim);
  text-align: center; }
.au-pop-item { padding: 8px 12px; font-size: var(--fs-body); color: var(--tx); cursor: pointer;
  border-radius: var(--r-m); }
.au-pop-item[data-highlighted] { background: var(--bg2); color: var(--cyan); }
</style>

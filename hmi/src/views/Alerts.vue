<script setup lang="ts">
// Alerts — the 告警中心 (spec §5.3): severity count chips (mono) + filters
// (asset / acked state, Reka Select) + TanStack Table (状态色左竖条 | 资产 |
// 标题 | 首次时间 mono | 持续时长 live-ticking mono | 确认 button). Row click
// → AckDialog; bulk ack (per-asset / fleet) sits right of the filter bar and
// goes through the same AckDialog (Reka AlertDialog second-confirms the sweep).
//
// Data: rt.alerts (runtime store; SSE alert stream + bootstrap loadAlerts).
// planned_downtime/unknown/insufficient never appear (backend exempt). The
// acked history folds into the same table behind the 确认状态 filter — the
// operator's note rides the row as a quoted block (spec: 备注展示为引用块).
//
// 持续时长: now − ts, re-ticked every 30s (live duration without a per-second
// render storm). Filters persist in localStorage (shift handover).
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  createColumnHelper, FlexRender, getCoreRowModel, getPaginationRowModel,
  useVueTable, type ColumnDef, type RowData,
} from '@tanstack/vue-table'
import {
  SelectContent, SelectItem, SelectItemText, SelectRoot, SelectTrigger,
  SelectValue, SelectViewport,
} from 'reka-ui'
import { BellRing } from '@lucide/vue'
import { useRuntime, type AlertRec } from '../stores/runtime'
import { toast } from '../stores/toast'
import { stateMeta, selfMeta } from '../theme/meta'
import { localizeConditionText } from '../copy'
import ObsPanel from '../components/ObsPanel.vue'
import EmptyState from '../components/EmptyState.vue'
import AckDialog from '../components/AckDialog.vue'
import TriageDrawer from '../components/TriageDrawer.vue'
import { buildBulkAckScope } from './alertScope'
import { i18n } from '../i18n'

// column meta: mono-column flag (timestamps/durations render --font-mono).
// TS augmentation on the module where ColumnMeta is DECLARED (table-core) —
// identical type params to TabHistory's `num` augmentation or they merge-fail.
declare module '@tanstack/table-core' {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  interface ColumnMeta<TData extends RowData, TValue> {
    mono?: boolean
  }
}

const rt = useRuntime()
const { locale } = useI18n()

// --------------------------------------------------------------- filters --
function readFilter(key: string, fallback = ''): string {
  try {
    return localStorage.getItem(key) || fallback
  } catch {
    return fallback
  }
}
function saveFilter(key: string, value: string): void {
  try {
    localStorage.setItem(key, value)
  } catch {
    // private/storage-disabled mode keeps filters only for this session
  }
}

const fAsset = ref(readFilter('ea_alert_asset'))
const fSeverity = ref(readFilter('ea_alert_sev'))
const fAcked = ref(readFilter('ea_alert_acked', 'open'))
watch(fAsset, (v) => saveFilter('ea_alert_asset', v || ''))
watch(fSeverity, (v) => saveFilter('ea_alert_sev', v || ''))
watch(fAcked, (v) => saveFilter('ea_alert_acked', v))

// labelKey (not a baked label): setup-time i18n.global.t froze the chips and
// select options in the boot language — a locale switch left them stale until
// remount (live-journey regression). Resolve through $t at render time.
const severities = [
  { value: 'warn', labelKey: 'meta.level.warn' },
  { value: 'critical', labelKey: 'meta.state.critical' },
  { value: 'offline', labelKey: 'meta.state.offline' },
  { value: 'stale', labelKey: 'meta.state.stale' },
  // agent self-alerts (W2): shown only when the system ledger has rows, so
  // machine-only deployments keep the familiar four-chip bar
  { value: 'self', labelKey: 'meta.self' },
]
const visibleSeverities = computed(() =>
  severities.filter((s) => s.value !== 'self'
    || rt.alerts.some((a) => normSubject(a) === 'self')))

const ACKED_OPTS = [
  { value: 'open', labelKey: 'alerts.open' },
  { value: 'acked', labelKey: 'alerts.acked' },
  { value: 'all', labelKey: 'alerts.all' },
]

// Reka Select forbids empty-string item values, so the "all" option carries a
// sentinel and a computed accessor maps it to the filter's '' (open) state.
const ALL_ASSETS = 'all-assets'
const ackedLabelKey = computed(() =>
  ACKED_OPTS.find((o) => o.value === fAcked.value)?.labelKey || 'alerts.open')
const fAssetSel = computed<string>({
  get: () => fAsset.value || ALL_ASSETS,
  set: (v: string) => { fAsset.value = v === ALL_ASSETS ? '' : v },
})
// dropdown filter: name/ID substring search so large fleets stay navigable
const assetFilter = ref('')
const filterableAssets = computed(() =>
  rt.assets.filter((a) => {
    const q = assetFilter.value.trim().toLowerCase()
    if (!q) return true
    return a.name.toLowerCase().includes(q) || a.asset_id.toLowerCase().includes(q)
  }))

/** severity count chips over the UNACKED set (mono numbers) */
const counts = computed<Record<string, number>>(() => {
  const out: Record<string, number> = { warn: 0, critical: 0, offline: 0, stale: 0, self: 0 }
  for (const a of rt.unackedAlerts) {
    const s = normSubject(a)
    if (s in out) out[s]++
    else if (a.overall_level === 'warn') out.warn++
    else if (a.overall_level === 'critical') out.critical++
  }
  return out
})

/** subject is the actionable vocabulary; 'crit' → 'critical' (stateMeta key) */
function normSubject(a: AlertRec): string {
  const s = a.subject || a.state || ''
  return s === 'crit' ? 'critical' : s
}
function levelColor(a: AlertRec): string {
  if (normSubject(a) === 'self') return selfMeta.color
  const m = stateMeta as Record<string, { color: string; labelKey: string }>
  return m[normSubject(a)]?.color || m[a.overall_level || '']?.color || m.unknown.color
}
function levelLabel(a: AlertRec): string {
  if (normSubject(a) === 'self') return i18n.global.t(selfMeta.labelKey)
  const m = stateMeta as Record<string, { color: string; labelKey: string }>
  const key = m[normSubject(a)]?.labelKey
  return key ? i18n.global.t(key) : normSubject(a) || i18n.global.t('alerts.fallbackSubject')
}

const filtered = computed<AlertRec[]>(() =>
  rt.alerts
    .filter((a) => (fAcked.value === 'all' ? true : fAcked.value === 'acked' ? a.acked : !a.acked))
    .filter((a) => !fAsset.value || a.asset_id === fAsset.value)
    .filter((a) => !fSeverity.value || normSubject(a) === fSeverity.value)
    .sort((a, b) => b.ts - a.ts))

function assetName(id: string): string {
  // the reserved system pseudo-asset renders a friendly operator label
  if (id === '_system') return i18n.global.t('meta.selfAsset')
  return rt.assetById(id)?.name || id
}
function fmtTs(ts: number): string {
  const d = new Date(ts * 1000)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

function displayHeadline(a: AlertRec): string {
  return localizeConditionText(a.headline || a.reason)
}

// live-ticking 持续时长 — 30s interval; a per-second tick would re-render the
// whole table every second for a column nobody reads at that resolution
const nowTick = ref(Date.now())
let tickTimer: number | null = null
onMounted(() => {
  tickTimer = window.setInterval(() => { nowTick.value = Date.now() }, 30_000)
})
onBeforeUnmount(() => { if (tickTimer !== null) window.clearInterval(tickTimer) })

function duration(ts: number): string {
  const s = Math.max(0, Math.floor((nowTick.value - ts * 1000) / 1000))
  if (s < 60) return i18n.global.t('dur.sec', { n: s })
  if (s < 3600) return i18n.global.t('dur.minSec', { m: Math.floor(s / 60), s: s % 60 })
  return i18n.global.t('dur.hourMin', { h: Math.floor(s / 3600), m: Math.floor((s % 3600) / 60) })
}

// ------------------------------------------------------------------ table --
const col = createColumnHelper<AlertRec>()
const columns = computed<ColumnDef<AlertRec, any>[]>(() => [
  col.accessor((r) => assetName(r.asset_id), { id: 'asset', header: i18n.global.t('navTitles.asset') }),
  col.accessor((r) => displayHeadline(r), { id: 'headline', header: i18n.global.t('alerts.headline') }),
  col.accessor((r) => fmtTs(r.ts), { id: 'ts', header: i18n.global.t('alerts.ts'), meta: { mono: true } }),
  col.accessor((r) => duration(r.ts), { id: 'dur', header: i18n.global.t('alerts.dur'), meta: { mono: true } }),
])
// ------------------------------------------------------------------ paging --
// 10 alerts per page (an operator triages a screen at a time). TanStack's
// pagination row model slices `filtered`; filter switches reset to page 0 via
// autoResetAllFilters-style manual watch (TanStack only auto-resets on DATA
// identity change, not on our computed filter outputs).
const ALERT_PAGE_SIZE = 10
const alertPage = ref(0)

watch(() => [fAcked.value, fAsset.value, fSeverity.value] as const, () => {
  alertPage.value = 0
})

const table = useVueTable<AlertRec>({
  get data() { return filtered.value },
  get columns() { return columns.value },
  getCoreRowModel: getCoreRowModel(),
  getPaginationRowModel: getPaginationRowModel(),
  state: {
    get pagination() { return { pageIndex: alertPage.value, pageSize: ALERT_PAGE_SIZE } },
  },
  onPaginationChange: (updater) => {
    const next = typeof updater === 'function' ? updater(table.getState().pagination) : updater
    alertPage.value = next.pageIndex
  },
  autoResetPageIndex: false,
})

const alertPageCount = computed(() => table.getPageCount())
const canAlertPrev = computed(() => table.getCanPreviousPage())
const canAlertNext = computed(() => table.getCanNextPage())
function alertPrev(): void { table.previousPage() }
function alertNext(): void { table.nextPage() }

// -------------------------------------------------------------- ack flows --
const ackTarget = ref<AlertRec | null>(null)
const bulkAssets = ref<string[] | undefined>(undefined)
const bulkFleet = ref(false)
const bulkSubject = ref<string | null>(null)
const dialogOpen = computed(() => ackTarget.value !== null || !!bulkAssets.value || bulkFleet.value)
// keep the component mounted through AckDialog's internal exit phase — an
// outer v-if here would unmount it before the fade-out can play (the
// "dialog vanishes instantly" finding); the portal renders nothing when idle
const ackMounted = ref(false)
watch(dialogOpen, (v) => { if (v) ackMounted.value = true }, { immediate: true })

function askAck(a: AlertRec): void {
  ackTarget.value = a
  bulkAssets.value = undefined
  bulkFleet.value = false
  bulkSubject.value = null
}
function askBulkAsset(): void {
  const scope = buildBulkAckScope(filtered.value, fSeverity.value)
  if (!scope.assetIds.length) { toast(i18n.global.t('alerts.noneUnacked'), 'warn'); return }
  ackTarget.value = null
  bulkAssets.value = scope.assetIds
  bulkFleet.value = false
  bulkSubject.value = scope.subject
}
function askBulkFleet(): void {
  const scope = buildBulkAckScope(rt.unackedAlerts, fSeverity.value)
  if (!scope.assetIds.length) { toast(i18n.global.t('alerts.noneUnacked'), 'warn'); return }
  ackTarget.value = null
  bulkAssets.value = undefined
  bulkFleet.value = true
  bulkSubject.value = scope.subject
}
function closeDialog(): void {
  ackTarget.value = null
  bulkAssets.value = undefined
  bulkFleet.value = false
  bulkSubject.value = null
}

// ---------------------------------------------------------- triage drawer --
// 快速定位: the 30-second "where do I look first?" card for one alert. Available
// on acked rows too (the experience loop reads better with history). Same
// exit-hold pattern as AckDialog: keep the component mounted through its
// internal fade-out; the portal renders nothing when idle.
const triageTarget = ref<AlertRec | null>(null)
const triageOpen = computed(() => triageTarget.value !== null)
const triageMounted = ref(false)
// freeze the last target so the fading drawer still shows its content while
// triageTarget is already null (same lastAlert hold as AckDialog)
const lastTriage = ref<AlertRec | null>(null)
watch(triageOpen, (v) => {
  if (v) {
    triageMounted.value = true
    lastTriage.value = triageTarget.value
  }
}, { immediate: true })
const shownTriage = computed(() => triageTarget.value ?? lastTriage.value)
function askTriage(a: AlertRec): void {
  triageTarget.value = a
}
function closeTriage(): void {
  triageTarget.value = null
}
</script>

<template>
  <div class="page al-page">
    <!-- ─── count chips + filters + bulk actions ─────────────────────────── -->
    <div class="al-top">
      <div class="al-chips">
        <button
          v-for="s in visibleSeverities"
          :key="s.value"
          type="button"
          class="al-chip"
          :class="{ 'al-chip-on': fSeverity === s.value }"
          :aria-pressed="fSeverity === s.value"
          @click="fSeverity = fSeverity === s.value ? '' : s.value"
        >
          <span class="al-chip-label">{{ $t(s.labelKey) }}</span>
          <span class="al-chip-n mono">{{ counts[s.value] || 0 }}</span>
        </button>
      </div>

      <div class="al-filters">
        <!-- :key=locale — Reka caches the selected item's text internally;
             a locale switch left the trigger showing the old language until
             the dropdown was reopened (live-journey regression) -->
        <SelectRoot :key="'asset-' + locale" v-model="fAssetSel" @update:open="(o: boolean) => { if (o) assetFilter = '' }">
          <SelectTrigger class="al-sel" :aria-label="$t('alerts.filterAsset')">
            <SelectValue :placeholder="fAsset ? assetName(fAsset) : $t('alerts.allAssets')" />
          </SelectTrigger>
          <SelectContent class="al-pop" position="popper" :side-offset="4">
            <!-- stopPropagation shields the filter input from reka's typeahead
                 nav — but Escape must REACH reka to close the popup, so only
                 swallow non-Escape keys -->
            <div
              class="al-pop-filter"
              @keydown="(e: KeyboardEvent) => { if (e.key !== 'Escape') e.stopPropagation() }"
            >
              <input
                v-model="assetFilter"
                class="al-pop-filter-input"
                type="search"
                inputmode="search"
                :aria-label="$t('asset.filterAssets')"
                :placeholder="$t('asset.filterPlaceholder', { n: rt.assets.length })"
              >
              <button
                v-if="assetFilter" type="button"
                class="al-pop-filter-clear"
                :aria-label="$t('asset.clearFilter')"
                @click="assetFilter = ''"
              >×</button>
            </div>
            <SelectViewport class="al-pop-viewport">
              <SelectItem :value="ALL_ASSETS" class="al-pop-item">{{ $t("alerts.allAssets") }}</SelectItem>
              <SelectItem
                v-if="rt.alerts.some((a) => a.asset_id === '_system')"
                value="_system" class="al-pop-item"
              >
                <SelectItemText>{{ $t('meta.selfAsset') }}</SelectItemText>
              </SelectItem>
              <SelectItem
                v-for="a in filterableAssets" :key="a.asset_id"
                :value="a.asset_id" class="al-pop-item"
              >
                <SelectItemText>{{ a.name }}</SelectItemText>
              </SelectItem>
              <div v-if="!filterableAssets.length" class="al-pop-no-match">{{ $t('asset.noAssetsMatch', { q: assetFilter.trim() }) }}</div>
            </SelectViewport>
          </SelectContent>
        </SelectRoot>

        <SelectRoot :key="'acked-' + locale" v-model="fAcked">
          <SelectTrigger class="al-sel" :aria-label="$t('alerts.filterAcked')">
            <SelectValue :placeholder="$t(ackedLabelKey)" />
          </SelectTrigger>
          <SelectContent class="al-pop" position="popper" :side-offset="4">
            <SelectItem
              v-for="o in ACKED_OPTS" :key="o.value"
              :value="o.value" class="al-pop-item"
            >
              <SelectItemText>{{ $t(o.labelKey) }}</SelectItemText>
            </SelectItem>
          </SelectContent>
        </SelectRoot>

        <div class="al-bulk">
          <button
            type="button"
            class="al-bulk-btn"
            :disabled="!filtered.some((a) => !a.acked)"
            @click="askBulkAsset"
          >{{ $t('alerts.bulkPage') }}</button>
          <button
            type="button"
            class="al-bulk-btn al-bulk-fleet"
            :disabled="!rt.unackedAlerts.length"
            @click="askBulkFleet"
          >{{ $t('alerts.bulkFleet') }}</button>
        </div>
      </div>
    </div>

    <!-- ─── table ────────────────────────────────────────────────────────── -->
    <ObsPanel :title="$t('alerts.records')" :meta="`${filtered.length} ${$t('overview.items')}`">
      <EmptyState
        v-if="!filtered.length"
        :label="rt.alertsPartialFailure ? $t('alerts.partialFailure') : $t('alerts.empty')"
        :hint="rt.alertsPartialFailure
          ? $t('alerts.partialFailureHint')
          : $t('alerts.emptyHint')"
      >
        <template #icon><BellRing :size="18" :stroke-width="1.5" /></template>
      </EmptyState>

      <template v-else>
      <table class="al-table">
        <thead>
          <tr>
            <th
              v-for="h in table.getHeaderGroups()[0]?.headers || []"
              :key="h.id"
              :class="{ 'al-mono-col': h.column.columnDef.meta?.mono }"
            >
              <FlexRender v-if="!h.isPlaceholder" :render="h.column.columnDef.header" :props="h.getContext()" />
            </th>
            <th class="al-act-col">{{ $t("alerts.actions") }}</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="row in table.getRowModel().rows"
            :key="`${row.original.asset_id}:${row.original.ts}`"
            class="al-row"
            :class="{ 'al-row-acked': row.original.acked }"
            role="button"
            tabindex="0"
            :aria-label="$t('alerts.viewAlert', { headline: displayHeadline(row.original) })"
            @click="askAck(row.original)"
            @keydown.enter.prevent="askAck(row.original)"
            @keydown.space.prevent="askAck(row.original)"
          >
            <td
              v-for="cell in row.getVisibleCells()"
              :key="cell.id"
              :class="[`al-col-${cell.column.id}`, { 'al-mono-col': cell.column.columnDef.meta?.mono }]"
              :data-label="({ asset: $t('navTitles.asset'), headline: $t('alerts.headline'), ts: $t('alerts.ts'), dur: $t('alerts.dur') } as Record<string, string>)[cell.column.id]"
            >
              <template v-if="cell.column.id === 'asset'">
                <span class="al-asset">
                  <span class="al-bar" :style="{ background: levelColor(row.original) }" />
                  <span>{{ cell.getValue() }}</span>
                </span>
              </template>
              <template v-else-if="cell.column.id === 'headline'">
                <span class="al-head">
                  <span class="al-headline">{{ cell.getValue() || '—' }}</span>
                  <span class="al-subject" :style="{ color: levelColor(row.original) }">
                    {{ levelLabel(row.original) }}</span>
                  <span v-if="row.original.acked" class="al-acked-tag">{{ $t("alerts.acked") }}</span>
                  <span v-if="row.original.ack_by" class="al-ackby-tag mono">{{ row.original.ack_by }}</span>
                </span>
                <!-- the operator's handling note renders as a quoted block -->
                <span v-if="(row.original as any).ack_note" class="al-note">
                  {{ $t("alerts.noteDisplay") }}{{ (row.original as any).ack_note }}
                </span>
              </template>
              <FlexRender v-else :render="cell.column.columnDef.cell" :props="cell.getContext()" />
            </td>
            <td class="al-act-col">
              <button
                v-if="normSubject(row.original) !== 'self'"
                type="button"
                class="al-triage"
                :aria-label="$t('triage.openAria', { headline: displayHeadline(row.original) })"
                @click.stop="askTriage(row.original)"
              >{{ $t('triage.open') }}</button>
              <button
                v-if="!row.original.acked"
                type="button"
                class="al-ack"
                :aria-label="$t('alerts.ackAria', { headline: displayHeadline(row.original) })"
                @click.stop="askAck(row.original)"
              >{{ $t('alerts.ackAlert') }}</button>
              <span v-else class="al-acked-done mono">{{ $t('alerts.acked') }}</span>
            </td>
          </tr>
        </tbody>
      </table>

      <!-- pager: 10 per page (ALERT_PAGE_SIZE); bulk actions above still act
           on the WHOLE filtered set, not just the visible page -->
      <div v-if="alertPageCount > 1" class="al-pager">
        <span class="al-pager-count mono">
          {{ $t('asset.pagerTotal', { page: alertPage + 1, total: alertPageCount, n: filtered.length }) }}
        </span>
        <span class="al-pager-spacer" />
        <button type="button" class="al-pager-btn" :disabled="!canAlertPrev" @click="alertPrev">
          {{ $t('asset.prevPage') }}
        </button>
        <button type="button" class="al-pager-btn" :disabled="!canAlertNext" @click="alertNext">
          {{ $t('asset.nextPage') }}
        </button>
      </div>
      </template>
    </ObsPanel>

    <AckDialog
      v-if="ackMounted"
      :alert="ackTarget"
      :assets="bulkAssets"
      :fleet="bulkFleet"
      :subject="bulkSubject || undefined"
      @close="closeDialog"
    />

    <TriageDrawer
      v-if="triageMounted && shownTriage"
      :open="triageOpen"
      :asset-id="shownTriage.asset_id"
      :alert-ts="shownTriage.ts"
      :headline="displayHeadline(shownTriage)"
      @close="closeTriage"
    />
  </div>
</template>

<style scoped>
.al-page { display: flex; flex-direction: column; gap: 14px; padding: 16px 18px;
  min-height: 0; flex: 1; overflow: hidden auto; }

.al-top { display: flex; align-items: center; justify-content: space-between;
  gap: 12px; flex-wrap: wrap; }
.al-chips { display: flex; gap: 8px; flex-wrap: wrap; }
.al-chip { display: inline-flex; align-items: center; gap: 8px;
  border: 1px solid var(--line); background: var(--bg1);
  border-radius: var(--r-pill); padding: 6px 12px; cursor: pointer; min-height: 32px;
  transition: var(--motion); }
.al-chip:hover { border-color: var(--line-2);
  box-shadow: var(--shadow-sm); }
.al-chip:active { transform: scale(0.96); }
.al-chip-on { border-color: var(--cyan-dim); background: var(--bg2);
  box-shadow: inset 0 0 0 1px var(--cyan-dim); }
.al-chip-label { font-size: var(--fs-body); color: var(--tx-dim); }
.al-chip-n { font-size: var(--fs-emphasis); color: var(--tx-hi); font-variant-numeric: tabular-nums; }

.al-filters { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.al-sel { display: inline-flex; align-items: center; gap: 8px;
  border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx-hi);
  font-size: var(--fs-body); padding: 6px 12px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; min-width: 0; transition: var(--motion); }
.al-sel:hover { border-color: var(--cyan-dim); }
.al-sel:active { transform: scale(0.98); }
.al-sel:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
/* the popper popup AND its slot children live in the global block at the
   bottom of this file — see the comment there. Reka renders these elements
   through its own components (SelectViewport etc.), so scoped data-v attrs
   are not guaranteed on any of them. */

.al-bulk { display: flex; gap: 8px; }
.al-bulk-btn { border: 1px solid var(--line-2); background: var(--bg2);
  color: var(--tx); font-size: var(--fs-body); padding: 6px 14px;
  border-radius: var(--r-pill); cursor: pointer; min-height: 34px; white-space: nowrap;
  transition: var(--motion); }
.al-bulk-btn:hover:not(:disabled) { border-color: var(--cyan-dim); color: var(--tx-hi); }
.al-bulk-btn:active:not(:disabled) { transform: scale(0.96); }
.al-bulk-btn:disabled { opacity: .45; cursor: default; transform: none; }
.al-bulk-fleet:not(:disabled) { color: var(--warn);
  border-color: color-mix(in srgb, var(--warn) 40%, var(--line-2)); }

/* table: hairline rows, severity bar inline with the asset cell */
.al-table { width: 100%; border-collapse: separate; border-spacing: 0 4px;
  font-size: 12px; }
.al-table th { text-align: left; padding: 6px 12px;
  color: var(--tx-dim); font-size: var(--fs-meta);
  font-weight: 600; letter-spacing: .08em; white-space: nowrap; }
.al-mono-col { font-family: var(--font-mono); font-variant-numeric: tabular-nums; }
.al-row { cursor: pointer; border-radius: var(--r-m); transition: var(--motion); }
.al-row:hover { background: var(--bg2);
  box-shadow: var(--shadow-sm); }
.al-row:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: -2px; }
.al-row td { padding: 9px 12px; color: var(--tx); vertical-align: top; }
.al-row td:first-child { border-radius: var(--r-m) 0 0 var(--r-m); }
.al-row td:last-child { border-radius: 0 var(--r-m) var(--r-m) 0; }
.al-row-acked { opacity: .62; }

.al-asset { display: inline-flex; align-items: center; gap: 8px; }
.al-bar { width: 2px; height: 16px; border-radius: 2px; flex-shrink: 0; }
.al-head { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.al-headline { font-size: var(--fs-emphasis); color: var(--tx-hi); }
.al-subject { font-size: var(--fs-meta); letter-spacing: .05em; }
.al-acked-tag { font-size: var(--fs-meta); color: var(--tx-dim); border: 1px solid var(--line-2);
  border-radius: var(--r-pill); padding: 0 7px; }
.al-ackby-tag { font-size: var(--fs-meta); color: var(--tx-dim); border: 1px solid var(--line-2);
  border-radius: var(--r-pill); padding: 0 7px; background: var(--bg2); }
.al-note { display: block; margin-top: 4px; font-size: var(--fs-body); color: var(--tx-dim);
  /* quoted note: indent + slightly dimmer ink instead of a side-stripe bar */
  padding: 2px 0 2px 10px; line-height: 1.5; }

.al-act-col { width: 176px; text-align: right; white-space: nowrap; }
.al-triage { border: 1px solid var(--line); background: transparent; color: var(--tx-dim);
  font-size: var(--fs-body); padding: 5px 12px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; margin-right: 6px; transition: var(--motion); }
.al-triage:hover { border-color: var(--cyan-dim); color: var(--cyan); }
.al-triage:active { transform: scale(0.96); }
.al-ack { border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); padding: 5px 14px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; transition: var(--motion); }
.al-ack:hover { border-color: var(--cyan-dim); color: var(--tx-hi); }
.al-ack:active { transform: scale(0.96); }
.al-acked-done { font-size: var(--fs-meta); color: var(--tx-dim); }

/* pager: count left, prev/next right — same rhythm as Audit/TabHistory */
.al-pager { display: flex; align-items: center; gap: 10px; padding: 10px 4px 2px;
  flex-wrap: wrap; }
.al-pager-count { font-size: var(--fs-meta); color: var(--tx-dim); }
.al-pager-spacer { flex: 1; }
.al-pager-btn { border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); padding: 5px 14px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; min-width: 64px; transition: var(--motion); }
.al-pager-btn:hover:not(:disabled) { border-color: var(--cyan-dim); color: var(--tx-hi); }
.al-pager-btn:disabled { opacity: .45; cursor: default; transform: none; }

/* breakpoint: tablet→stack (project-wide 899.98px; phone grid = 699.98px,
   detail-tab side rail = 1099.98px; do not invent new widths) */
@media (max-width: 899.98px) {
  .al-page { padding: 12px 10px 76px; }
  .al-top { align-items: stretch; }
  .al-chips { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); width: 100%; }
  .al-chip { justify-content: space-between; min-height: 44px; }
  .al-filters { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); width: 100%; }
  .al-sel, .al-bulk-btn { justify-content: space-between; min-height: 44px; width: 100%; }
  .al-bulk { grid-column: 1 / -1; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .al-table { display: block; width: 100%; }
  .al-table thead { display: none; }
  .al-table tbody { display: block; width: 100%; }
  .al-filters > div:empty { display: none; }
  .al-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 6px 10px;
    padding: 10px; }
  .al-row td { display: block; min-width: 0; padding: 0; font-size: var(--fs-body); }
  .al-col-asset { grid-column: 1; grid-row: 1; }
  .al-col-headline { grid-column: 1 / -1; grid-row: 2; overflow-wrap: anywhere; }
  .al-col-ts, .al-col-dur { display: flex !important; gap: 6px; align-items: baseline; }
  .al-col-ts { grid-column: 1; grid-row: 3; }
  .al-col-dur { grid-column: 2; grid-row: 3; justify-content: flex-end; }
  .al-col-ts::before, .al-col-dur::before { content: attr(data-label); color: var(--tx-dim);
    font-family: var(--font-sans); font-size: var(--fs-meta); white-space: nowrap; }
  .al-act-col { grid-column: 2; grid-row: 1; width: auto; }
  .al-triage { min-width: 56px; min-height: 40px; }
  .al-ack { min-width: 56px; min-height: 40px; }
}
</style>

<style>
/* ── popper popup: GLOBAL block, scoped cannot reach it ──────────────────
   reka teleports SelectContent to <body>, OUTSIDE this component's template,
   and renders the container plus SelectViewport through its own components —
   Vue scoped styles compile to `.al-pop[data-v-xxx]` and those elements
   carry no data-v attribute, so scoped rules NEVER matched (the popup
   rendered unstyled = transparent). Every class below is applied to
   teleported reka content. */
.al-pop {
  border: 1px solid var(--line-2);
  background: var(--bg1);
  border-radius: var(--r-m);
  z-index: 70;
  box-shadow: var(--shadow-md);
  overflow: hidden;
  /* opacity-only entrance: reka positions poppers via an inline transform —
     a CSS transform animation would override it and make the popup jump */
  animation: al-pop-in var(--dur-1) var(--ease-out);
}
@keyframes al-pop-in { from { opacity: 0; } to { opacity: 1; } }
.al-pop-filter { position: relative; display: flex; align-items: center;
  border-bottom: 1px solid var(--line); }
.al-pop-filter-input { flex: 1; background: none; border: 0; color: var(--tx-hi);
  font-size: var(--fs-body); font-family: inherit; padding: 9px 28px 9px 12px;
  min-height: 36px; }
.al-pop-filter-input:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: -2px; }
.al-pop-filter-input::placeholder { color: var(--tx-dim); }
.al-pop-filter-input::-webkit-search-cancel-button { display: none; }
.al-pop-filter-clear { position: absolute; right: 4px; font-size: var(--fs-emphasis);
  color: var(--tx-dim); cursor: pointer; padding: 4px 8px; min-width: 30px; min-height: 30px;
  border: 0; border-radius: var(--r-pill); background: none; }
.al-pop-filter-clear:hover { color: var(--tx-hi); background: var(--bg2); }
.al-pop-viewport { max-height: 260px; overflow-y: auto; overscroll-behavior: contain; }
.al-pop-no-match { padding: 14px 12px; font-size: var(--fs-body); color: var(--tx-dim);
  text-align: center; }
.al-pop-item { padding: 8px 12px; font-size: var(--fs-body); color: var(--tx); cursor: pointer;
  border-radius: var(--r-m); }
.al-pop-item[data-highlighted] { background: var(--bg2); color: var(--cyan); }
</style>

<!-- TabLive — the 实时 tab (spec §5.2): left column (1.6fr), one metric chart per
     configured metric (threshold bands + dashed limits); right column (1fr), the
     latest AI interpretation (today's report conclusion — violet, provenance
     line, silently hidden when there is no report) + the active alerts card
     (state-colored bar + 确认).

     HISTORY + LIVE MERGE (carried over from the old Monitor.vue):
       * fetchSnapshots(id, 40, true) → oldest-first rows with per-metric arrays
       * every live `snapshot` payload (the runtime store already drains the ONE
         telemetry socket into rt.live[assetId]) is merged in CHRONOLOGICAL
         position — history is oldest→newest, so a naive push-then-unshift ran
         the chart backwards — deduped by window_end, re-sorted, capped at 60
       * each metric's series picks ONLY its own value (m.max ?? m.mean): the
         first-metric-only shape is an /api/overview sparkline artifact, not
         something this tab should inherit
       * a metrics-less backfill tick (loadOverview writes rt.live without a
         metrics array) merges over the existing history row instead of
         replacing it — replacing it would erase the chart point -->
<script setup lang="ts">
import { computed, inject, onMounted, ref, watch } from 'vue'
import { useRuntime, type AlertRec, type SnapshotPayload } from '../../stores/runtime'
import { localizeConditionText } from '../../copy'
import { fetchAlerts, fetchReport, fetchSnapshots } from '../../api'
import { levelMeta, stateMeta, stateLabel, levelLabel, type AlertLevel, type AssetState } from '../../theme/meta'
import { currentLocale, i18n } from '../../i18n'
import { toast } from '../../stores/toast'
import ObsPanel from '../../components/ObsPanel.vue'
import MetricChart from '../../components/MetricChart.vue'
import MetricSpark from '../../components/MetricSpark.vue'
import EmptyState from '../../components/EmptyState.vue'
import AckDialog from '../../components/AckDialog.vue'
import type { MetricSpecMeta } from '../../theme/meta'
import { createRequestSequence } from '../../utils/requestSequence'
import {
  canAcknowledgeAll, canFoldAlerts, shouldRefreshAlertsForSnapshot, visibleAlerts,
} from './liveAlerts'

const props = defineProps<{ assetId: string; refreshTick?: number }>()

const rt = useRuntime()
// openQa(assetId) — the App shell's injected hook (fix A: the drawer opens with
// THIS asset's context); the AI card's 追问 button reuses it instead of making
// the operator find the rail entry themselves.
const openQa = inject<(assetId?: string) => void>('openQa', () => {})
// parent-provided tab switch (AssetDetail provide) — 查看报告 jumps to the
// reports tab without inventing a route-level deep link.
const gotoTab = inject<(tab: string) => void>('gotoTab', () => {})

const card = computed(() => rt.assetById(props.assetId))
const live = computed<SnapshotPayload | null>(() => rt.liveFor(props.assetId) || null)
const displayName = computed(() => card.value?.name || props.assetId)

const loading = ref(false)
const history = ref<SnapshotPayload[]>([])

// -------------------------------------------------------- metric chart feed --
/** metric specs from the card's config — the band + unit source of truth */
const specs = computed<MetricSpecMeta[]>(() =>
  (card.value?.config?.metrics || card.value?.metrics || []) as MetricSpecMeta[])

/** one authoritative metric-key order: newest live metrics → newest history row
 * with metrics → config spec order (same priority ladder as old Monitor) */
const metricKeys = computed<string[]>(() => {
  const lm = live.value?.metrics
  if (lm?.length) return lm.map((m) => m.key)
  const withMetrics = [...history.value].reverse().find((r) => r.metrics?.length)
  if (withMetrics?.metrics?.length) return withMetrics.metrics.map((m) => m.key)
  return specs.value.map((m) => m.key)
})

function specOf(key: string): MetricSpecMeta {
  return specs.value.find((m) => m.key === key) || { key, unit: '' }
}

// ---------------------------------------------------- overview mode (plan B) --
// Many-metric assets (scan-configured, 20+) no longer stack one 230px chart
// per metric into a mile-long scroll. OVERVIEW rows are one compact line per
// metric (spark + bands + live value + level); expanded rows mount the full
// chart. Severity-pinned ordering keeps excursions at the top.
const OVERVIEW_THRESHOLD = 10
const OVERVIEW_PAGE_SIZE = 20

const expandedKeys = ref<Set<string>>(new Set())
const mode = ref<'auto' | 'overview' | 'charts'>('auto')
const overviewPage = ref(0)

/** auto → overview when the metric count crosses the threshold; the operator
 *  can always override via the toggle, which freezes the choice until reset. */
const isOverview = computed(() =>
  mode.value === 'overview'
  || (mode.value === 'auto' && metricKeys.value.length > OVERVIEW_THRESHOLD))

const levelRank: Record<AlertLevel, number> = { crit: 0, warn: 1, ok: 2 }

/** overview rows: severity first (crit > warn > ok), then config order */
const overviewRows = computed(() =>
  metricKeys.value
    .map((key, i) => ({ key, order: i, level: currents.value[key]?.level || 'ok' as AlertLevel }))
    .sort((a, b) =>
      levelRank[a.level] - levelRank[b.level] || a.order - b.order))

/** abnormal rows (warn/crit) stay on screen ONE unpaged block — an excursion
 *  must never hide behind "page 3 of 5". Everything ok pages stably by
 *  config order: level flapping re-ranks the abnormal block live, but a
 *  browsing operator's page content never reflows under them. */
const abnormalRows = computed(() => overviewRows.value.filter((r) => r.level !== 'ok'))
const okRows = computed(() => overviewRows.value.filter((r) => r.level === 'ok'))

const okPageCount = computed(() => Math.max(1, Math.ceil(okRows.value.length / OVERVIEW_PAGE_SIZE)))
const okPageRows = computed(() =>
  okRows.value.slice(
    overviewPage.value * OVERVIEW_PAGE_SIZE,
    (overviewPage.value + 1) * OVERVIEW_PAGE_SIZE,
  ))

function toggleExpanded(key: string): void {
  const next = new Set(expandedKeys.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  expandedKeys.value = next
}

// asset switch clears the drill-down state (rows belong to the old asset).
// Merged into the loadAll watcher below — see that one for history.**

const unitOf = (key: string): string => specOf(key).unit || ''

function levelFromMetric(lv: string | undefined): AlertLevel {
  if (lv === 'warn') return 'warn'
  if (lv === 'critical' || lv === 'crit') return 'crit'
  return 'ok'
}

/** latest value + level per metric key: live tick → newest history row */
const currents = computed<Record<string, { v: number | null; level: AlertLevel }>>(() => {
  const out: Record<string, { v: number | null; level: AlertLevel }> = {}
  const read = (m: { key: string; max?: number | null; mean?: number | null; level?: string }) => {
    out[m.key] = {
      v: typeof m.max === 'number' ? m.max : m.mean ?? null,
      level: levelFromMetric(m.level),
    }
  }
  for (const m of live.value?.metrics || []) read(m)
  if (Object.keys(out).length) return out
  const row = [...history.value].reverse().find((r) => r.metrics?.length)
  for (const m of row?.metrics || []) read(m)
  return out
})

// page-bounds guard — MUST stay below `currents`: creating a watch forces a
// baseline read of its source (okPageCount → okRows → overviewRows → currents),
// and `currents` lives in a temporal dead zone until this line in setup order.
// Placing the watch above it crashed the whole asset page with a ReferenceError.
// Computed refs alone are lazy and order-free; only WATCHES are eager on setup.
watch([okPageCount], () => {
  if (overviewPage.value >= okPageCount.value) overviewPage.value = okPageCount.value - 1
})

function fmtVal(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—'
  return Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(1)
}

/** per-metric points, oldest → newest, from the merged history rows */
function seriesOf(key: string): Array<{ ts: number; v: number }> {
  const out: Array<{ ts: number; v: number }> = []
  const seen = new Set<string>()
  for (const r of history.value) {
    if (!r.window_end || seen.has(r.window_end)) continue
    const m = r.metrics?.find((x) => x.key === key)
    const v = m ? (typeof m.max === 'number' ? m.max : m.mean) : undefined
    if (typeof v !== 'number' || !Number.isFinite(v)) continue
    const t = new Date(r.window_end).getTime()
    if (!Number.isFinite(t)) continue
    seen.add(r.window_end)
    out.push({ ts: t / 1000, v })
  }
  return out
}

// ------------------------------------------------------- history + live merge --
// seq guard: a slow snapshot fetch for asset A must never land after the
// operator switched to asset B, and a stale refetch must never clobber newer
// live SSE points already merged into history (refresh-tick + asset-switch
// both call loadHistory while the previous request may still be in flight)
const loadSequence = createRequestSequence()
const alertLoadSequence = createRequestSequence()
const lastAlertWindowEnd = ref('')

async function loadHistory() {
  const mySeq = loadSequence.next()
  const asset = props.assetId
  if (!asset) return
  loading.value = true
  try {
    const rows = await fetchSnapshots(asset, 40, true)
    if (!loadSequence.isCurrent(mySeq) || asset !== props.assetId) return
    history.value = Array.isArray(rows) ? rows : []
  } catch {
    if (loadSequence.isCurrent(mySeq)) toast(i18n.global.t('history.loadFailed'), 'warn')
  } finally {
    if (loadSequence.isCurrent(mySeq)) loading.value = false
  }
}

// the store's telemetry handler REPLACES rt.live[assetId] with a fresh object
// on every snapshot event, so this watch fires per tick and merges the payload
// (full per-metric arrays — not the overview's first-metric-only series) into
// the chart history at its chronological position.
// loadOverview also writes rt.live[assetId] (a metrics-less backfill row); when
// such a payload lands on an existing history row, merge over it instead of
// replacing it — a plain replace would drop that row's metrics and erase the
// chart point for the window it covers.
watch(live, (v) => {
  if (!v?.window_end || v.asset_id !== props.assetId) return
  // Alert creation is committed with the snapshot. A metrics-less backfill for
  // the same window must not refetch, but a new sample window must refresh the
  // actionable rows instead of leaving "no active alerts" beside a warn chart.
  if (shouldRefreshAlertsForSnapshot(
    v.asset_id, props.assetId, v.window_end, lastAlertWindowEnd.value,
  )) {
    lastAlertWindowEnd.value = v.window_end
    void loadAlerts()
  }
  const i = history.value.findIndex((r) => r.window_end === v.window_end)
  const incoming = { ...v }
  if (i >= 0) {
    const existing = history.value[i]
    const hasMetrics = Array.isArray(incoming.metrics) && incoming.metrics.length > 0
    // in-place splice keeps the ARRAY REFERENCE — Vue's reactivity flags a
    // mutation but every consumer (MetricChart props.points, computed list)
    // still sees the same identity, so the chart's incremental-update path
    // can diff against the last render instead of forcing a full rebuild.
    history.value.splice(
      i, 1,
      hasMetrics ? incoming : { ...existing, ...incoming, metrics: existing.metrics },
    )
  } else {
    history.value.push(incoming)
  }
  history.value.sort((a, b) => (a.window_end || '').localeCompare(b.window_end || ''))
  // cap in place — never rebind the array; NaN-safe as all window_ends are strings
  const capAt = Math.max(0, history.value.length - 60)
  if (capAt > 0) history.value.splice(0, capAt)
})

// 立即采集 without SSE (SSE down → no snapshot tick): the parent bumps
// refresh-tick after the run completes, so reload both views of the same run.
watch(() => props.refreshTick, (tick, prev) => {
  if (tick === undefined || prev === undefined) return
  void Promise.all([loadHistory(), loadAlerts()])
})

// ------------------------------------------------------------------- report --
// AI 解读卡 data = today's report conclusion. The API returns {date, report_md,
// meta, …}; the conclusion is the first Executive Summary paragraph (mirrors the
// backend's _extract_conclusion for the learn loop). Any failure — no report
// today, gated, 404 — hides the card silently: "no interpretation" is a normal
// state, not an error surface.
const report = ref<{
  date: string
  report_md?: string | null
  provider?: string
  meta?: { generated_at?: string; provider?: string } | null
} | null>(null)

function todayStr(): string {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

function extractConclusion(md: string): string {
  if (!md) return ''
  const seg = md.includes('## Executive Summary')
    ? (md.split('## Executive Summary', 2)[1] || '')
    : md
  const first = seg.split('\n\n').map((s) => s.trim()).find(Boolean) || ''
  // strip bold markers — the card renders plain text (see extractSectionLine)
  return first.replace(/\*\*/g, '').replace(/\s*\n\s*/g, ' ').slice(0, 400)
}

/** first actionable line of a report section — the section headers are the
 * backend's fixed report template (generator.py: ## Anomalies & Detections /
 * ## Recommendations); the card surfaces the top item of each instead of
 * dropping them entirely. Returns '' when the section is absent/empty.
 * Bold markers are stripped — this is plain text in a one-line hint, not md. */
function extractSectionLine(md: string, header: string): string {
  if (!md || !md.includes(header)) return ''
  const seg = md.split(header, 2)[1] || ''
  // stop at the NEXT section header — template sections are all '## ...'
  const body = seg.split(/\n## /)[0]
  const first = body.split('\n')
    .map((s) => s.replace(/^[-*\d.]*\s*/, '').trim())
    .filter(Boolean)[0] || ''
  return first.replace(/\*\*/g, '').replace(/\s*\n\s*/g, ' ').slice(0, 160)
}

const conclusion = computed(() =>
  report.value?.report_md ? extractConclusion(report.value.report_md) : '')

/** top anomaly / recommendation lines — rendered as single-line hints with the
 * full line in title; the deep detail lives in the 报告 tab */
const anomalyLine = computed(() =>
  report.value?.report_md
    ? extractSectionLine(report.value.report_md, '## Anomalies & Detections') : '')
const adviceLine = computed(() =>
  report.value?.report_md
    ? extractSectionLine(report.value.report_md, '## Recommendations') : '')

/** report age — live-ticking via rt.nowSec (SECONDS; generated_at is epoch MS
 * when parsed — the two-unit rule from the dataAge lesson applies here too) */
const reportAgeText = computed(() => {
  const iso = report.value?.meta?.generated_at || ''
  const t = iso ? new Date(iso).getTime() : NaN
  if (!Number.isFinite(t)) return ''
  const s = Math.max(0, Math.floor((rt.nowSec * 1000 - t) / 1000))
  if (s < 60) return i18n.global.t('common.justNow')
  if (s < 3600) return i18n.global.t('common.minutesAgo', { n: Math.floor(s / 60) })
  if (s < 86400) return i18n.global.t('common.hoursAgo', { n: Math.floor(s / 3600) })
  return i18n.global.t('common.daysAgo', { n: Math.floor(s / 86400) })
})
/** interpretation older than the freshness gate reads dimmed — old reads
 * deserve a visual “this is not the current picture” cue, same as dataAge */
const reportStale = computed(() => {
  const iso = report.value?.meta?.generated_at || ''
  const t = iso ? new Date(iso).getTime() : NaN
  return Number.isFinite(t) && rt.nowSec * 1000 - t > rt.dataFreshnessS * 1000
})

/** HH:mm 来源 — the report's generated_at (UTC iso → local wall clock) */
const reportTime = computed(() => {
  const iso = report.value?.meta?.generated_at || ''
  const t = iso ? new Date(iso).getTime() : NaN
  if (!Number.isFinite(t)) return ''
  const d = new Date(t)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}`
})

const reportSource = computed(() =>
  (report.value?.meta?.provider || report.value?.provider || '')
    .replace(/^mock-online$/, i18n.global.t('asset.simulatedSource')))

function fmtWindowEnd(value?: string): string {
  if (!value) return ''
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return ''
  return new Intl.DateTimeFormat(currentLocale(), {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  }).format(date)
}

async function loadReport() {
  const mySeq = loadSequence.current()
  const asset = props.assetId
  report.value = null
  try {
    const doc = await fetchReport(asset, todayStr())
    if (!loadSequence.isCurrent(mySeq) || asset !== props.assetId) return
    if (doc?.report_md) report.value = doc
  } catch {
    /* 静默隐藏 */
  }
}

// ------------------------------------------------------------------- alerts --
// asset-local unacked alerts (fetched here so the tab owns its own refresh;
// rt.alerts stays the fleet-wide mirror for badges).
interface AlertRow {
  ts: number
  subject?: string
  state?: string
  reason?: string
  headline?: string
  window_end?: string
  overall_level?: string
}

const alerts = ref<AlertRow[]>([])

async function loadAlerts() {
  // History and alerts have different response times; sharing the history
  // sequence would discard a valid alert response whenever a run refetches both.
  const mySeq = alertLoadSequence.next()
  const asset = props.assetId
  try {
    const rows = await fetchAlerts(asset, false)
    if (!alertLoadSequence.isCurrent(mySeq) || asset !== props.assetId) return
    alerts.value = (Array.isArray(rows) ? rows : []).sort((a, b) => (b.ts || 0) - (a.ts || 0))
    alertsFailed.value = false
  } catch {
    // failed read must not render as "无活跃告警": keep prior rows on asset
    // switch, or surface an empty-but-failed state via toast on cold load
    if (!alertLoadSequence.isCurrent(mySeq) || asset !== props.assetId) return
    if (alerts.value.length) {
      toast(i18n.global.t('asset.alertsRefreshFailed'), 'warn')
    } else {
      alerts.value = []
      alertsFailed.value = true
    }
  }
}

const alertsFailed = ref(false)

function resetAlertsState(): void {
  alertsFailed.value = false
}

/** the left bar tone: subject is the actionable vocabulary (warn/critical/
 * offline/stale from server derive_alert); state is the fallback */
function alertColor(a: AlertRow): string {
  const s = a.subject || a.state || ''
  const m = (s === 'crit' ? 'critical' : s) as keyof typeof stateMeta
  return stateMeta[m]?.color || stateMeta.unknown.color
}

function alertLabel(a: AlertRow): string {
  const s = a.subject || a.state || ''
  const m = (s === 'crit' ? 'critical' : s) as keyof typeof stateMeta
  return m ? stateLabel(m as AssetState) : i18n.global.t('alerts.fallbackSubject')
}

const ackTarget = ref<AlertRec | null>(null)
const ackBulk = ref(false)
const ackMounted = ref(false)
watch([ackTarget, ackBulk], ([target, bulk]) => {
  if (target || bulk) ackMounted.value = true
}, { immediate: true })

function ackOne(a: AlertRow): void {
  ackBulk.value = false
  ackTarget.value = { ...a, state: a.state || '', asset_id: props.assetId, acked: false,
    headline: a.headline || '', reason: a.reason || '', window_end: a.window_end || '',
    dedup_key: `${props.assetId}:${a.subject || a.state || ''}:${a.ts}` }
}

function ackAll(): void {
  ackTarget.value = null
  ackBulk.value = true
}

function closeAck(): void {
  ackTarget.value = null
  ackBulk.value = false
}

async function onAcknowledged(): Promise<void> {
  // Re-read both paths: alerts can arrive between confirmation and this event.
  // Optimistically clearing the local array would hide those new active rows.
  await loadAlerts()
}

// ── alert card enhancements: duration / trigger metrics / fold / ack-all ──

/** alert age — live-ticking via rt.nowSec; ts is epoch SECONDS from the
 * backend (derive_alert writes time.time()) — seconds here, no unit mixing */
function alertAgeText(a: AlertRow): string {
  if (!a.ts) return ''
  const s = Math.max(0, rt.nowSec - a.ts)
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m`
  if (s < 86400) return `${Math.floor(s / 3600)}h`
  return `${Math.floor(s / 86400)}d`
}

/** metric(s) currently in warn/crit — the on-screen facts behind a warn/crit
 * subject (derive_alert fires on overall_level, which the engine derives from
 * the worst metric level). Same-facts rule: offline/stale subjects and empty
 * matches render no trigger row — we never invent a cause. */
const triggerMetrics = computed(() =>
  Object.entries(currents.value)
    .filter(([, c]) => c.level !== 'ok')
    .map(([key, c]) => ({ key, ...c })))

/** >3 alerts collapse: the side column must stay scannable and never bury the
 * AI card below a 20-row alert pile (the plant-wide-outage shape). */
const alertsExpanded = ref(false)
const showAckAll = computed(() => canAcknowledgeAll(alerts.value.length))
const showAlertFold = computed(() => canFoldAlerts(alerts.value.length))
const alertRows = computed(() => visibleAlerts(alerts.value, alertsExpanded.value))

// ---------------------------------------------------------------- lifecycle --
async function loadAll() {
  resetAlertsState()
  await loadHistory()
  loadReport()
  loadAlerts()
}

onMounted(() => { loadAll() })

// asset switch (route param change → new prop value) reloads everything.
// history MUST also reset: charts pull their feed from history (currents'
// fallback path reads the newest metrics-bearing row), so keeping the old
// asset's rows would draw the PREVIOUS device's curve under the new header.
watch(() => props.assetId, (v, o) => {
  if (!v || v === o) return
  report.value = null
  closeAck()
  alerts.value = []
  lastAlertWindowEnd.value = ''
  alertsFailed.value = false
  expandedKeys.value = new Set()
  overviewPage.value = 0
  history.value = []   // killing the old asset's series immediately (P0 fix)
  loadAll()
})
</script>

<template>
  <div class="tl">
    <div class="tl-charts">
      <!-- ── 模式切换器：点位多时自动概览，可手动锁定 ───────────────────────── -->
      <div v-if="metricKeys.length > OVERVIEW_THRESHOLD" class="tl-mode mono">
        <span class="tl-mode-count">{{ $t("asset.metricCount", { n: metricKeys.length }) }}</span>
        <span class="tl-spacer" />
        <button
          v-for="m in ['auto', 'overview', 'charts'] as const"
          :key="m"
          type="button"
          class="tl-mode-btn"
          :class="{ 'is-on': mode === m }"
          @click="mode = m"
        >{{ $t(`asset.mode.${m}`) }}</button>
      </div>

      <!-- ── 概览列表：异常行置顶（不分页、实时重排），正常行稳定分页；
           点击行就地展开大图（图表直接出现在所点击行下方，不再置顶） ── -->
      <div v-if="isOverview" class="tl-overview" :aria-label="$t('asset.metricOverview')">
        <template v-for="row in abnormalRows" :key="row.key">
          <button
            type="button"
            class="tl-row"
            :class="row.level !== 'ok' ? `tl-row-${row.level}` : ''"
            :aria-expanded="expandedKeys.has(row.key)"
            :title="expandedKeys.has(row.key) ? $t('asset.collapse', { key: row.key }) : $t('asset.expand', { key: row.key })"
            @click="toggleExpanded(row.key)"
          >
            <span class="tl-dot" :style="{ background: levelMeta[row.level].color }" />
            <span class="tl-key mono">{{ row.key }}</span>
            <span class="tl-spark"><MetricSpark
              :points="seriesOf(row.key).map((p) => p.v)"
              :spec="specOf(row.key)"
              :level="row.level"
            /></span>
            <span class="tl-val mono" :style="{ color: levelMeta[row.level].color }">
              {{ currents[row.key] ? fmtVal(currents[row.key].v) : '—' }}
              <span class="tl-unit">{{ unitOf(row.key) }}</span>
            </span>
            <span class="tl-level" :style="{ color: levelMeta[row.level].color }">
              {{ levelLabel(row.level) }}
            </span>
          </button>
          <div v-if="expandedKeys.has(row.key)" class="tl-expand">
            <div class="mc-wrap">
              <MetricChart
                v-if="seriesOf(row.key).length"
                :spec="specOf(row.key)"
                :points="seriesOf(row.key)"
                :unit="unitOf(row.key)"
              />
              <EmptyState
                v-else-if="!loading"
                :label="$t('asset.noSamplesYet')"
                :hint="$t('asset.noSamplesHint')"
              />
              <div v-else class="mc-skeleton skeleton" aria-hidden="true" />
            </div>
          </div>
        </template>

        <div v-if="abnormalRows.length" class="tl-sep" role="presentation" />

        <template v-for="row in okPageRows" :key="row.key">
          <button
            type="button"
            class="tl-row"
            :aria-expanded="expandedKeys.has(row.key)"
            :title="expandedKeys.has(row.key) ? $t('asset.collapse', { key: row.key }) : $t('asset.expand', { key: row.key })"
            @click="toggleExpanded(row.key)"
          >
            <span class="tl-dot" :style="{ background: levelMeta[row.level].color }" />
            <span class="tl-key mono">{{ row.key }}</span>
            <span class="tl-spark"><MetricSpark
              :points="seriesOf(row.key).map((p) => p.v)"
              :spec="specOf(row.key)"
              :level="row.level"
            /></span>
            <span class="tl-val mono" :style="{ color: levelMeta[row.level].color }">
              {{ currents[row.key] ? fmtVal(currents[row.key].v) : '—' }}
              <span class="tl-unit">{{ unitOf(row.key) }}</span>
            </span>
            <span class="tl-level" :style="{ color: levelMeta[row.level].color }">
              {{ levelLabel(row.level) }}
            </span>
          </button>
          <div v-if="expandedKeys.has(row.key)" class="tl-expand">
            <div class="mc-wrap">
              <MetricChart
                v-if="seriesOf(row.key).length"
                :spec="specOf(row.key)"
                :points="seriesOf(row.key)"
                :unit="unitOf(row.key)"
              />
              <EmptyState
                v-else-if="!loading"
                :label="$t('asset.noSamplesYet')"
                :hint="$t('asset.noSamplesHint')"
              />
              <div v-else class="mc-skeleton skeleton" aria-hidden="true" />
            </div>
          </div>
        </template>

        <!-- pager: abnormal rows excluded from the count — they are always visible -->
        <div v-if="okPageCount > 1" class="tl-pager mono">
          <span class="tl-pager-count">
            {{ $t('asset.pageOf', { page: overviewPage + 1, total: okPageCount }) }} · {{ $t('asset.okTotal', { n: okRows.length }) }}
          </span>
          <span class="tl-spacer" />
          <button
            type="button"
            class="tl-mode-btn"
            :disabled="overviewPage <= 0"
            @click="overviewPage--"
          >{{ $t('asset.prevPage') }}</button>
          <button
            type="button"
            class="tl-mode-btn"
            :disabled="overviewPage >= okPageCount - 1"
            @click="overviewPage++"
          >{{ $t('asset.nextPage') }}</button>
        </div>
      </div>

      <!-- ── 全图模式（原布局）：点位少时默认走这里 ──────────────────────────── -->
      <ObsPanel
        v-for="key in isOverview ? [] : metricKeys"
        :key="key"
        :title="key"
        :meta="unitOf(key) || undefined"
      >
        <template #actions>
          <span v-if="currents[key]" class="mc-now mono">
            <span class="mc-now-val" :style="{ color: levelMeta[currents[key].level].color }">
              {{ fmtVal(currents[key].v) }}<span class="mc-now-unit">{{ unitOf(key) }}</span>
            </span>
            <span class="mc-now-level" :style="{ color: levelMeta[currents[key].level].color }">
              {{ levelLabel(currents[key].level) }}
            </span>
          </span>
        </template>
        <div class="mc-wrap">
          <MetricChart
            v-if="seriesOf(key).length"
            :spec="specOf(key)"
            :points="seriesOf(key)"
            :unit="unitOf(key)"
          />
          <EmptyState
            v-else-if="!loading"
            :label="$t('asset.noSamplesYet')"
            :hint="$t('asset.noSamplesHint')"
          />
          <div v-else class="mc-skeleton skeleton" aria-hidden="true" />
        </div>
      </ObsPanel>

      <ObsPanel v-if="!loading && !metricKeys.length" :title="$t('asset.tabs.live')">
        <EmptyState :label="$t('asset.noMetrics')" :hint="$t('asset.noMetricsHint')" />
      </ObsPanel>
    </div>

    <div class="tl-side">
      <!-- ─── AI 解读卡（紫 = AI 专属色）：结论 + 异常/建议行 + 时效 + 动作 ── -->
      <ObsPanel
        v-if="conclusion"
        :title="$t('asset.aiCard')"
        :meta="reportAgeText || undefined"
        :class="{ 'ai-panel-stale': reportStale }"
      >
        <div class="ai" :class="{ 'ai-stale': reportStale }">
          <p class="ai-text">{{ conclusion }}</p>
          <!-- top anomaly / advice line: one hint each, full text in title;
               the deep detail stays in the 报告 tab (nav: ai-actions) -->
          <div v-if="anomalyLine || adviceLine" class="ai-lines">
            <div v-if="anomalyLine" class="ai-line ai-line-anomaly" :title="anomalyLine">
              <span class="ai-line-tag">{{ $t("asset.aiAbnormal") }}</span>
              <span class="ai-line-text">{{ anomalyLine }}</span>
            </div>
            <div v-if="adviceLine" class="ai-line ai-line-advice" :title="adviceLine">
              <span class="ai-line-tag">{{ $t("asset.aiAdvice") }}</span>
              <span class="ai-line-text">{{ adviceLine }}</span>
            </div>
          </div>
          <div class="ai-prov mono">
            <span class="ai-marker">AI</span>
            <span>{{ $t('asset.aiBasedOn') }} {{ report?.date }} {{ reportTime }}{{ reportSource ? ` · ${reportSource}` : '' }}</span>
          </div>
          <!-- actions: ask a follow-up with THIS asset context / jump to the
               full report — the two exits every static card was missing -->
          <div class="ai-actions">
            <button type="button" class="ai-act" @click="openQa(props.assetId)">
              <span class="ai-act-ico">⌁</span>{{ $t("asset.aiFollowUp") }}
            </button>
            <button type="button" class="ai-act" @click="gotoTab('reports')">
              <span class="ai-act-ico">▤</span>{{ $t("asset.aiOpenReport") }}
            </button>
          </div>
        </div>
      </ObsPanel>

      <!-- ─── 活跃告警卡：持续时长 + 触发指标 + 折叠 + 全部确认 ──────────── -->
      <ObsPanel
        :title="$t('asset.activeAlerts')"
        :meta="alerts.length ? `${alerts.length} ${$t('overview.items')}` : undefined"
      >
        <template v-if="alerts.length">
          <!-- trigger metrics: the on-screen facts behind a warn/crit subject →
               same-facts rule (offline/stale show nothing, we never invent a cause) -->
          <div v-if="triggerMetrics.length" class="al-triggers mono">
            <span
              v-for="tm in triggerMetrics"
              :key="tm.key"
              class="al-trigger"
              :style="{ color: levelMeta[tm.level].color }"
              :title="$t('common.metricNow', { key: tm.key, val: `${fmtVal(tm.v)}${unitOf(tm.key) ? ' ' + unitOf(tm.key) : ''}` })"
            >{{ tm.key }} · {{ fmtVal(tm.v) }}</span>
          </div>
          <div v-if="showAckAll" class="al-bulk">
            <button type="button" class="al-bulk-btn" @click="ackAll()">
              {{ $t('asset.ackDeviceAlerts', { n: alerts.length }) }}
            </button>
          </div>
          <div
            v-for="a in alertRows"
            :key="a.ts"
            class="al"
            :style="{ '--al-c': alertColor(a) }"
          >
            <div class="al-head">
              <span class="al-tag" :style="{ color: alertColor(a) }">{{ alertLabel(a) }}</span>
              <!-- duration replaces the flat timestamp: an operator triages by
                   “how long has this been going on”, not by wall clock -->
              <span class="al-ts mono">{{ alertAgeText(a) ? $t('asset.ongoing', { dur: alertAgeText(a) }) : fmtWindowEnd(a.window_end) }}</span>
              <button
                type="button"
                class="al-ack"
                @click="ackOne(a)"
              >{{ $t('common.confirm') }}</button>
            </div>
            <div class="al-body">{{ localizeConditionText(a.headline || a.reason) }}</div>
          </div>
          <!-- Folding is independent of the device-wide acknowledgement action. -->
          <div v-if="showAlertFold" class="al-fold mono">
            <button type="button" class="al-fold-btn" @click="alertsExpanded = !alertsExpanded">
              {{ alertsExpanded ? $t('asset.collapseAll') : $t('asset.expandAll', { n: alerts.length }) }}
            </button>
          </div>
        </template>
        <EmptyState
          v-else-if="alertsFailed"
          :label="$t('asset.alertsLoadFailed')"
          :hint="$t('asset.alertsLoadHint', { name: displayName })"
        />
        <EmptyState v-else :label="$t('asset.noActiveAlerts')" :hint="$t('asset.noActiveAlertsHint', { name: displayName })" />
      </ObsPanel>
    </div>
    <AckDialog
      v-if="ackMounted"
      :alert="ackTarget"
      :assets="ackBulk ? [props.assetId] : undefined"
      @close="closeAck"
      @confirmed="onAcknowledged"
    />
  </div>
</template>

<style scoped>
.tl {
  display: grid;
  grid-template-columns: 1.6fr 1fr;
  gap: 14px;
  align-items: start;
}
.tl-charts { display: flex; flex-direction: column; gap: 14px; min-width: 0; }
.tl-side { display: flex; flex-direction: column; gap: 14px; min-width: 0; }
/* grouped-row rhythm: give the ObsPanel bodies air */
.tl-side :deep(.op-body) { display: flex; flex-direction: column; gap: 6px; padding: 10px; }

/* ── mode switcher (only when many metrics) ─────────────────────────────── */
.tl-mode { display: flex; align-items: center; gap: 8px; font-size: var(--fs-meta);
  color: var(--tx-dim); padding: 0 2px; }
.tl-mode-count { letter-spacing: .06em; }
.tl-spacer { flex: 1; }
.tl-mode-btn { border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); padding: 4px 12px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; letter-spacing: .04em; transition: var(--motion); }
.tl-mode-btn:hover { color: var(--tx-hi); border-color: var(--cyan-dim); }
.tl-mode-btn.is-on { border-color: var(--cyan-dim); color: var(--cyan);
  background: var(--cyan-dim); }
.tl-mode-btn:disabled { opacity: .45; cursor: default; transform: none; }

/* ── overview rows: one compact line per metric ────────────────────────── */
.tl-overview { display: flex; flex-direction: column; gap: 6px;
  border: 1px solid var(--line); border-radius: var(--r-lg);
  background: var(--bg1); padding: 10px; box-shadow: var(--shadow-md), var(--panel-hi); }
.tl-row { display: grid; grid-template-columns: 10px minmax(96px, 150px) minmax(40px, 1fr) minmax(96px, auto) 48px;
  align-items: center; gap: 10px; padding: 8px 14px; text-align: left;
  background: none; border: none; border-radius: var(--r-m);
  color: var(--tx); font: inherit; cursor: pointer; min-height: 46px;
  transition: var(--motion); }
/* last row hands its divider to the pager's border-top (or the container's
 * own bottom border when there is no pager) — otherwise both paint = 2px */
.tl-row:last-of-type { border-bottom: none; }
.tl-row:hover { background: var(--bg2); box-shadow: var(--shadow-sm); }
.tl-row:active { transform: scale(0.99); }
.tl-row:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: -2px; }
.tl-row-warn { background: color-mix(in srgb, var(--warn) 6%, transparent); }
.tl-row-crit { background: color-mix(in srgb, var(--crit) 9%, transparent); }
/* tinted rows deepen their OWN tint on hover — a background swap to --bg2
   would erase the severity color; brightness stays as the light cue */
.tl-row-warn:hover { background: color-mix(in srgb, var(--warn) 11%, transparent);
  filter: brightness(1.1); }
.tl-row-crit:hover { background: color-mix(in srgb, var(--crit) 14%, transparent);
  filter: brightness(1.1); }
.tl-dot { width: 8px; height: 8px; border-radius: 50%; justify-self: center; }
.tl-key { font-size: var(--fs-body); color: var(--tx-hi); overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; }
.tl-spark { min-width: 0; }
.tl-val { font-size: var(--fs-emphasis); font-weight: 600; font-variant-numeric: tabular-nums;
  text-align: right; white-space: nowrap; }
.tl-unit { font-size: var(--fs-meta); color: var(--tx-dim); margin-left: 2px; }
.tl-level { font-size: var(--fs-meta); letter-spacing: .08em; text-align: right; }

/* in-place expansion: the drill-down chart renders directly under the row
 * that opened it (no pinned block at the top) — the eye stays where it
 * clicked. Cyan left rail marks the expanded slice; bg2 wash separates it. */
.tl-expand { position: relative; background: linear-gradient(180deg, rgba(255, 255, 255, 0.015), transparent),
  var(--bg2); border-radius: var(--r-m); }
.tl-expand::before { content: ''; position: absolute; left: 0; top: 8px; bottom: 8px;
  width: 2px; border-radius: 1px; background: var(--cyan-dim); }

.tl-sep { height: 1px; background: linear-gradient(90deg, transparent, var(--line-2), transparent);
  margin: 4px 12px; border-radius: 1px; }
.tl-pager { display: flex; align-items: center; gap: 10px; padding: 8px 4px 2px;
  font-size: var(--fs-meta); color: var(--tx-dim); flex-wrap: wrap; }
.tl-pager-count { letter-spacing: .04em; }
.tl-pager .tl-mode-btn:disabled { opacity: .45; cursor: default; }

/* chart panel head: current value readout */
.mc-now { display: inline-flex; align-items: baseline; gap: 8px; }
.mc-now-val { font-size: 14px; font-weight: 600; font-variant-numeric: tabular-nums; }
.mc-now-unit { font-size: var(--fs-meta); color: var(--tx-dim); margin-left: 2px; }
.mc-now-level { font-size: var(--fs-meta); letter-spacing: .08em; }
.mc-wrap { padding: 4px 8px 6px; }
.mc-skeleton { height: 230px; }

/* AI interpretation card — violet ONLY here (spec: 紫 = AI 解读专属色) */
.ai { padding: 12px 14px 14px; border-left: 2px solid var(--violet);
  background: linear-gradient(180deg, var(--violet-bg), transparent 120%);
  border-radius: var(--r-m); margin: 0; }
.ai-text { margin: 0; font-size: var(--fs-emphasis); color: var(--tx-hi); line-height: 1.65; }
/* stale read: the whole card dims + loses the violet rail so “this is not the
   current picture” is legible at a glance, mirroring dataAge's fact-stale cue */
.ai-stale { opacity: .6; border-left-color: var(--line-2); background: none; }
.ai-panel-stale { border-color: var(--line-2); }

/* anomaly / advice hint rows — one line each, tag + ellipsized text; the full
   line rides in title, the deep detail stays in the 报告 tab */
.ai-lines { margin-top: 8px; display: flex; flex-direction: column; gap: 4px; }
.ai-line { display: flex; align-items: baseline; gap: 8px; min-width: 0;
  font-size: var(--fs-body); line-height: 1.45; }
.ai-line-tag { flex-shrink: 0; font-size: var(--fs-meta); letter-spacing: .1em;
  border: 1px solid currentColor; border-radius: 2px; padding: 0 4px;
  color: var(--tx-dim); }
.ai-line-anomaly .ai-line-tag { color: var(--warn); }
.ai-line-advice .ai-line-tag { color: var(--cyan); }
.ai-line-text { color: var(--tx); overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; }

/* action row: 追问 (opens QA drawer with THIS asset) / 查看报告 (jumps to
   the reports tab) — the two exits a static card was missing */
.ai-actions { margin-top: 10px; display: flex; gap: 8px; }
.ai-act { display: inline-flex; align-items: center; gap: 6px;
  border: 1px solid var(--violet-bg); background: transparent;
  color: var(--violet); font-size: 11px; padding: 4px 12px; border-radius: var(--r-pill);
  cursor: pointer; min-height: 34px; letter-spacing: .04em; transition: var(--motion); }
.ai-act:hover { background: var(--violet-bg);
  border-color: var(--violet); color: var(--tx-hi); }
.ai-act:active { transform: scale(0.96); }
.ai-act-ico { font-size: 12px; line-height: 1; }

.ai-prov { margin-top: 10px; display: flex; align-items: center; gap: 8px;
  font-size: var(--fs-meta); color: var(--tx-dim); }
.ai-marker { color: var(--violet); font-weight: 700; letter-spacing: .14em;
  border: 1px solid var(--violet); border-radius: 2px; padding: 0 4px; }

/* alert card: state-colored left bar (spec §5.3 visual language) */
.al { position: relative; padding: 10px 14px 10px 15px; border-radius: var(--r-m);
  background: var(--bg2); box-shadow: var(--shadow-xs); transition: var(--motion); }
.al:last-of-type { border-bottom: 0; }
.al:hover { box-shadow: var(--shadow-sm); }
.al::before { content: ''; position: absolute; left: 6px; top: 10px; bottom: 10px;
  width: 2px; border-radius: 1px; background: var(--al-c, var(--unknown)); }
.al-head { display: flex; align-items: center; gap: 10px; }
.al-tag { font-size: 11px; font-weight: 700; letter-spacing: .1em; flex-shrink: 0; }
.al-ts { flex: 1; font-size: var(--fs-meta); color: var(--tx-dim);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.al-ack { border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); padding: 4px 12px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; white-space: nowrap; transition: var(--motion); }
.al-ack:hover { background: var(--bg3); border-color: var(--cyan-dim); color: var(--tx-hi); }
.al-ack:active { transform: scale(0.96); }
.al-ack:disabled { opacity: .55; cursor: default; transform: none; }
.al-body { margin-top: 5px; font-size: 12px; color: var(--tx); line-height: 1.5; }

/* trigger metrics strip — the on-screen facts behind a warn/crit subject;
   color = the metric's own level. One compact row above the alert list. */
.al-triggers { display: flex; flex-wrap: wrap; gap: 6px 14px; padding: 8px 14px;
  border-bottom: 1px solid var(--line); font-size: var(--fs-meta); }
.al-trigger { letter-spacing: .04em; white-space: nowrap; cursor: default; }

/* Folding is a list-display concern, separate from bulk acknowledgement. */
.al-fold { display: flex; align-items: center; gap: 10px; padding: 4px 4px 0;
  font-size: var(--fs-meta); color: var(--tx-dim); }
.al-bulk { display: flex; justify-content: flex-end; padding: 0 0 4px; }
.al-bulk-btn { border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); padding: 4px 12px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; white-space: nowrap; transition: var(--motion); }
.al-bulk-btn:hover { background: var(--bg3); border-color: var(--cyan-dim); color: var(--tx-hi); }
.al-bulk-btn:active { transform: scale(0.96); }
.al-bulk-btn:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.al-fold-btn { border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); padding: 4px 12px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; white-space: nowrap; transition: var(--motion); }
.al-fold-btn:hover { background: var(--bg3); border-color: var(--cyan-dim); color: var(--tx-hi); }
.al-fold-btn:active { transform: scale(0.96); }
.al-fold-btn:disabled { opacity: .55; cursor: default; transform: none; }

/* breakpoint: detail-tab side-rail collapse (1099.98px — asset tabs only) */
@media (max-width: 1099.98px) {
  .tl { grid-template-columns: 1fr; }
}

@media (max-width: 699.98px) {
  .tl-row { grid-template-columns: 8px minmax(0, 1fr) auto; gap: 8px; }
  .tl-spark { grid-column: 2; grid-row: 2; min-height: 20px; }
  .tl-val { grid-column: 3; grid-row: 1; }
  .tl-level { grid-column: 3; grid-row: 2; }
  .tl-mode-btn, .al-fold-btn, .al-bulk-btn { min-height: 40px; }
  .ai-act { min-height: 40px; }
  .ai-prov { flex-wrap: wrap; }
}
</style>

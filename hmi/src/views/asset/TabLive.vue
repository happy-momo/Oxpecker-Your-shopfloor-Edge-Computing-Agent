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
import { computed, onMounted, ref, watch } from 'vue'
import { useRuntime, type SnapshotPayload } from '../../stores/runtime'
import { localizeConditionText } from '../../copy'
import { ackAlert, fetchAlerts, fetchReport, fetchSnapshots } from '../../api'
import { levelMeta, stateMeta, type AlertLevel } from '../../theme/meta'
import { toast } from '../../stores/toast'
import ObsPanel from '../../components/ObsPanel.vue'
import MetricChart from '../../components/MetricChart.vue'
import MetricSpark from '../../components/MetricSpark.vue'
import EmptyState from '../../components/EmptyState.vue'
import type { MetricSpecMeta } from '../../theme/meta'
import { createRequestSequence } from '../../utils/requestSequence'

const props = defineProps<{ assetId: string; refreshTick?: number }>()

const rt = useRuntime()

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

// asset switch clears the drill-down state (rows belong to the old asset)
watch(() => props.assetId, () => {
  expandedKeys.value = new Set()
  overviewPage.value = 0
})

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
    if (loadSequence.isCurrent(mySeq)) toast('历史快照加载失败', 'warn')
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
  const i = history.value.findIndex((r) => r.window_end === v.window_end)
  const incoming = { ...v }
  if (i >= 0) {
    const existing = history.value[i]
    const hasMetrics = Array.isArray(incoming.metrics) && incoming.metrics.length > 0
    history.value.splice(
      i, 1,
      hasMetrics ? incoming : { ...existing, ...incoming, metrics: existing.metrics },
    )
  } else {
    history.value.push(incoming)
  }
  history.value.sort((a, b) => (a.window_end || '').localeCompare(b.window_end || ''))
  history.value = history.value.slice(-60)
})

// 立即采集 without SSE (SSE down → no snapshot tick): the parent bumps
// refresh-tick after the run completes, so reload history directly here.
watch(() => props.refreshTick, (tick, prev) => {
  if (tick === undefined || prev === undefined) return
  loadHistory()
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
  return first.replace(/\s*\n\s*/g, ' ').slice(0, 400)
}

const conclusion = computed(() =>
  report.value?.report_md ? extractConclusion(report.value.report_md) : '')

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
    .replace(/^mock-online$/, '模拟数据'))

function fmtWindowEnd(value?: string): string {
  if (!value) return ''
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return ''
  return new Intl.DateTimeFormat('zh-CN', {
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
  const mySeq = loadSequence.current()
  const asset = props.assetId
  try {
    const rows = await fetchAlerts(asset, false)
    if (!loadSequence.isCurrent(mySeq) || asset !== props.assetId) return
    alerts.value = (Array.isArray(rows) ? rows : []).sort((a, b) => (b.ts || 0) - (a.ts || 0))
  } catch {
    // failed read must not render as "无活跃告警": keep prior rows on asset
    // switch, or surface an empty-but-failed state via toast on cold load
    if (!loadSequence.isCurrent(mySeq) || asset !== props.assetId) return
    if (alerts.value.length) {
      toast('活跃告警刷新失败，显示的可能是过期数据', 'warn')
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
  return stateMeta[m]?.label || '告警'
}

const acking = ref<Record<number, boolean>>({})

/** 确认 — a plain ackAlert call for this task (note-less). The full AckDialog
 * (备注 textarea → feedback ledger) is Task 9 and will replace this handler. */
async function ackOne(a: AlertRow) {
  if (acking.value[a.ts]) return
  acking.value[a.ts] = true
  try {
    await ackAlert(props.assetId, a.ts)
    alerts.value = alerts.value.filter((x) => x.ts !== a.ts)
    toast('告警已确认')
  } catch (e) {
    toast(e instanceof Error ? `确认失败：${e.message}` : '确认失败', 'crit')
  } finally {
    acking.value[a.ts] = false
  }
}

// ---------------------------------------------------------------- lifecycle --
async function loadAll() {
  resetAlertsState()
  await loadHistory()
  loadReport()
  loadAlerts()
}

onMounted(() => { loadAll() })

// asset switch (route param change → new prop value) reloads everything
watch(() => props.assetId, (v, o) => {
  if (!v || v === o) return
  report.value = null
  alerts.value = []
  alertsFailed.value = false
  expandedKeys.value = new Set()
  overviewPage.value = 0
  loadAll()
})
</script>

<template>
  <div class="tl">
    <div class="tl-charts">
      <!-- ── 模式切换器：点位多时自动概览，可手动锁定 ───────────────────────── -->
      <div v-if="metricKeys.length > OVERVIEW_THRESHOLD" class="tl-mode mono">
        <span class="tl-mode-count">{{ metricKeys.length }} 项指标</span>
        <span class="tl-spacer" />
        <button
          v-for="m in ['auto', 'overview', 'charts'] as const"
          :key="m"
          type="button"
          class="tl-mode-btn"
          :class="{ 'is-on': mode === m }"
          @click="mode = m"
        >{{ { auto: '自动', overview: '概览', charts: '全图' }[m] }}</button>
      </div>

      <!-- ── 概览列表：异常行置顶（不分页、实时重排），正常行稳定分页；
           点击行就地展开大图（图表直接出现在所点击行下方，不再置顶） ── -->
      <div v-if="isOverview" class="tl-overview" aria-label="指标概览">
        <template v-for="row in abnormalRows" :key="row.key">
          <button
            type="button"
            class="tl-row"
            :class="row.level !== 'ok' ? `tl-row-${row.level}` : ''"
            :aria-expanded="expandedKeys.has(row.key)"
            :title="expandedKeys.has(row.key) ? `收起 ${row.key}` : `展开 ${row.key} 大图`"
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
              {{ levelMeta[row.level].label }}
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
                label="暂无该指标样本"
                hint="点击「立即采集」获取第一个窗口"
              />
              <div v-else class="mc-skeleton" aria-hidden="true" />
            </div>
          </div>
        </template>

        <div v-if="abnormalRows.length" class="tl-sep" role="presentation" />

        <template v-for="row in okPageRows" :key="row.key">
          <button
            type="button"
            class="tl-row"
            :aria-expanded="expandedKeys.has(row.key)"
            :title="expandedKeys.has(row.key) ? `收起 ${row.key}` : `展开 ${row.key} 大图`"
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
              {{ levelMeta[row.level].label }}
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
                label="暂无该指标样本"
                hint="点击「立即采集」获取第一个窗口"
              />
              <div v-else class="mc-skeleton" aria-hidden="true" />
            </div>
          </div>
        </template>

        <!-- pager: abnormal rows excluded from the count — they are always visible -->
        <div v-if="okPageCount > 1" class="tl-pager mono">
          <span class="tl-pager-count">
            第 {{ overviewPage + 1 }} / {{ okPageCount }} 页 · 共 {{ okRows.length }} 项正常指标
          </span>
          <span class="tl-spacer" />
          <button
            type="button"
            class="tl-mode-btn"
            :disabled="overviewPage <= 0"
            @click="overviewPage--"
          >上一页</button>
          <button
            type="button"
            class="tl-mode-btn"
            :disabled="overviewPage >= okPageCount - 1"
            @click="overviewPage++"
          >下一页</button>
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
              {{ levelMeta[currents[key].level].label }}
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
            label="暂无该指标样本"
            hint="点击「立即采集」获取第一个窗口"
          />
          <div v-else class="mc-skeleton" aria-hidden="true" />
        </div>
      </ObsPanel>

      <ObsPanel v-if="!loading && !metricKeys.length" title="实时">
        <EmptyState label="暂无指标数据" hint="配置指标或先采集一个窗口" />
      </ObsPanel>
    </div>

    <div class="tl-side">
      <!-- ─── AI 解读卡（紫 = AI 专属色） ─────────────────────────────────────── -->
      <ObsPanel
        v-if="conclusion"
        title="AI 解读"
        :meta="reportTime ? `${reportTime} 来源` : undefined"
      >
        <div class="ai">
          <p class="ai-text">{{ conclusion }}</p>
          <div class="ai-prov mono">
            <span class="ai-marker">AI</span>
            <span>依据报告 {{ report?.date }} {{ reportTime }}{{ reportSource ? ` · ${reportSource}` : '' }}</span>
          </div>
        </div>
      </ObsPanel>

      <!-- ─── 活跃告警卡 ──────────────────────────────────────────────────────── -->
      <ObsPanel title="活跃告警" :meta="alerts.length ? `${alerts.length} 条` : undefined">
        <template v-if="alerts.length">
          <div v-for="a in alerts" :key="a.ts" class="al" :style="{ '--al-c': alertColor(a) }">
            <div class="al-head">
              <span class="al-tag" :style="{ color: alertColor(a) }">{{ alertLabel(a) }}</span>
              <span class="al-ts mono">{{ fmtWindowEnd(a.window_end) }}</span>
              <button
                type="button"
                class="al-ack"
                :disabled="!!acking[a.ts]"
                @click="ackOne(a)"
              >{{ acking[a.ts] ? '确认中…' : '确认' }}</button>
            </div>
            <div class="al-body">{{ localizeConditionText(a.headline || a.reason) }}</div>
          </div>
        </template>
        <EmptyState
          v-else-if="alertsFailed"
          label="告警加载失败"
          :hint="`无法读取 ${displayName} 的活跃告警`"
        />
        <EmptyState v-else label="无活跃告警" :hint="`${displayName} 当前无需处理`" />
      </ObsPanel>
    </div>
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

/* ── mode switcher (only when many metrics) ─────────────────────────────── */
.tl-mode { display: flex; align-items: center; gap: 8px; font-size: 10.5px;
  color: var(--tx-dim); padding: 0 2px; }
.tl-mode-count { letter-spacing: .06em; }
.tl-spacer { flex: 1; }
.tl-mode-btn { border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: 11px; padding: 4px 12px; border-radius: var(--r-s); cursor: pointer;
  min-height: 26px; letter-spacing: .04em; }
.tl-mode-btn:hover { color: var(--tx-hi); border-color: var(--cyan-dim); }
.tl-mode-btn.is-on { border-color: var(--cyan-dim); color: var(--cyan); }
.tl-mode-btn:disabled { opacity: .45; cursor: default; }

/* ── overview rows: one compact line per metric ────────────────────────── */
.tl-overview { display: flex; flex-direction: column; border: 1px solid var(--line);
  border-radius: var(--r-m); background: var(--bg1); overflow: hidden; }
.tl-row { display: grid; grid-template-columns: 10px 150px 1fr 110px 44px;
  align-items: center; gap: 10px; padding: 6px 12px; text-align: left;
  background: none; border: none; border-bottom: 1px solid var(--line);
  color: var(--tx); font: inherit; cursor: pointer; min-height: 42px; }
/* last row hands its divider to the pager's border-top (or the container's
 * own bottom border when there is no pager) — otherwise both paint = 2px */
.tl-row:last-of-type { border-bottom: none; }
.tl-row:hover { background: var(--bg2); }
.tl-row:focus-visible { outline: 1px solid var(--cyan-dim); }
.tl-row-warn { background: color-mix(in srgb, var(--warn) 6%, transparent); }
.tl-row-crit { background: color-mix(in srgb, var(--crit) 9%, transparent); }
.tl-row-warn:hover, .tl-row-crit:hover { filter: brightness(1.25); }
.tl-dot { width: 8px; height: 8px; border-radius: 50%; justify-self: center; }
.tl-key { font-size: 11.5px; color: var(--tx-hi); overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; }
.tl-spark { min-width: 0; }
.tl-val { font-size: 12.5px; font-weight: 600; font-variant-numeric: tabular-nums;
  text-align: right; white-space: nowrap; }
.tl-unit { font-size: 9.5px; color: var(--tx-dim); margin-left: 2px; }
.tl-level { font-size: 9.5px; letter-spacing: .08em; text-align: right; }

/* in-place expansion: the drill-down chart renders directly under the row
 * that opened it (no pinned block at the top) — the eye stays where it
 * clicked. Cyan left rail marks the expanded slice; bg2 wash separates it. */
.tl-expand { position: relative; background: var(--bg2);
  border-bottom: 1px solid var(--line); }
.tl-expand::before { content: ''; position: absolute; left: 0; top: 0; bottom: 0;
  width: 2px; background: var(--cyan-dim); }

.tl-sep { height: 1px; background: var(--line-2); margin: 0 12px; }
.tl-pager { display: flex; align-items: center; gap: 10px; padding: 7px 12px;
  font-size: 10.5px; color: var(--tx-dim); border-top: 1px solid var(--line);
  flex-wrap: wrap; }
.tl-pager-count { letter-spacing: .04em; }
.tl-pager .tl-mode-btn:disabled { opacity: .45; cursor: default; }

/* chart panel head: current value readout */
.mc-now { display: inline-flex; align-items: baseline; gap: 8px; }
.mc-now-val { font-size: 14px; font-weight: 600; font-variant-numeric: tabular-nums; }
.mc-now-unit { font-size: 10px; color: var(--tx-dim); margin-left: 2px; }
.mc-now-level { font-size: 10px; letter-spacing: .08em; }
.mc-wrap { padding: 4px 8px 6px; }
.mc-skeleton { height: 230px; }

/* AI interpretation card — violet ONLY here (spec: 紫 = AI 解读专属色) */
.ai { padding: 2px 2px 4px; border-left: 2px solid var(--violet); margin: 12px 14px; }
.ai-text { margin: 0; font-size: 12.5px; color: var(--tx-hi); line-height: 1.65; }
.ai-prov { margin-top: 10px; display: flex; align-items: center; gap: 8px;
  font-size: 10px; color: var(--tx-dim); }
.ai-marker { color: var(--violet); font-weight: 700; letter-spacing: .14em;
  border: 1px solid var(--violet); border-radius: 2px; padding: 0 4px; }

/* alert card: state-colored left bar (spec §5.3 visual language) */
.al { position: relative; padding: 10px 14px 10px 16px; border-bottom: 1px solid var(--line); }
.al:last-child { border-bottom: 0; }
.al::before { content: ''; position: absolute; left: 0; top: 8px; bottom: 8px;
  width: 2px; background: var(--al-c, var(--unknown)); }
.al-head { display: flex; align-items: center; gap: 10px; }
.al-tag { font-size: 11px; font-weight: 700; letter-spacing: .1em; flex-shrink: 0; }
.al-ts { flex: 1; font-size: 10px; color: var(--tx-dim);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.al-ack { border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: 11px; padding: 4px 12px; border-radius: var(--r-s); cursor: pointer;
  min-height: 32px; white-space: nowrap; }
.al-ack:hover { background: var(--bg3); border-color: var(--cyan-dim); color: var(--tx-hi); }
.al-ack:disabled { opacity: .55; cursor: default; }
.al-body { margin-top: 5px; font-size: 12px; color: var(--tx); line-height: 1.5; }

/* breakpoint: detail-tab side-rail collapse (1099.98px — asset tabs only) */
@media (max-width: 1099.98px) {
  .tl { grid-template-columns: 1fr; }
}
</style>

<script setup lang="ts">
// TabReports — the 报告 tab (spec §5.2): left date list (fetchReports) + right
// DATA-SCOPE badge (deterministic provenance, cyan) + MarkdownView body
// (marked + DOMPurify) + TaskProgress generation (run: triggerReport → token →
// /stream/task/{token}; bug B fixed by TaskProgress) + authenticated
// .md/.json download (downloadFile rides the bearer token; window.open would
// 401 under PIN mode).
//
// The report body is AI content → its frame is violet; the DATA-SCOPE badge
// and the action row stay cyan (facts + actions). Asset switch mid-flight is
// guarded by a request sequence so A's slower response never paints B's view.
import { onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Download, FileText, RefreshCw } from '@lucide/vue'
import { downloadReport, fetchReport, fetchReports, triggerReport } from '../../api'
import { apiMsg } from '../../i18n/apiMsg'
import { toast } from '../../stores/toast'
import { useRuntime } from '../../stores/runtime'
import ObsPanel from '../../components/ObsPanel.vue'
import EmptyState from '../../components/EmptyState.vue'
import ScopeBadge from '../../components/ScopeBadge.vue'
import MarkdownView from '../../components/MarkdownView.vue'
import TaskProgress from '../../components/TaskProgress.vue'

const props = defineProps<{ assetId: string }>()

const { t } = useI18n()
const rt = useRuntime()

// --------------------------------------------------------------- data state --
interface ReportListRow {
  date: string
  degraded?: boolean
  provider?: string
  meta?: Record<string, any> | null
  has_report?: boolean
}
interface ReportDoc {
  date?: string
  report_md?: string | null
  meta?: Record<string, any> | null
  degraded?: boolean
  provider?: string
}

const list = ref<ReportListRow[]>([])
const current = ref<ReportDoc | null>(null)
const selectedDate = ref('')
const loadingList = ref(false)
const loadingDetail = ref(false)
const listError = ref('')
let seq = 0   // stale-response guard across asset switches

const displayName = (row: ReportListRow): string =>
  row.provider || row.meta?.provider || '—'

// ------------------------------------------------------------------- loads --
async function loadList(): Promise<void> {
  if (!props.assetId) return
  const mySeq = ++seq
  loadingList.value = true
  listError.value = ''
  try {
    const rows = await fetchReports(props.assetId)
    if (mySeq !== seq) return
    list.value = Array.isArray(rows) ? (rows as ReportListRow[]) : []
    // clear the list spinner BEFORE awaiting open(): open() takes its own seq
    // ticket, which would strand this guard and leave the reload button
    // disabled forever (the detail pane has its own loadingDetail state)
    loadingList.value = false
    // open the newest day by default; keep the current selection if it survives
    const dates = list.value.map((r) => r.date)
    const target = dates.includes(selectedDate.value)
      ? selectedDate.value
      : (dates[0] || '')
    if (target) await open(target)
    else current.value = null
  } catch (e) {
    if (mySeq !== seq) return
    // failed READ ≠ "no reports": showing 暂无报告 here invites the engineer
    // to regenerate instead of retrying (carried over from the old Reports.vue)
    listError.value = apiMsg(e)
    list.value = []
    current.value = null
  } finally {
    if (mySeq === seq) loadingList.value = false
  }
}

async function open(date: string): Promise<void> {
  const mySeq = ++seq   // own ticket: a click during loadList's auto-open must
                        // not race it (selectedDate B with current A)
  selectedDate.value = date
  loadingDetail.value = true
  try {
    const doc = await fetchReport(props.assetId, date)
    if (mySeq !== seq) return   // asset switched mid-flight
    current.value = doc
  } catch (e) {
    if (mySeq !== seq) return
    toast(e instanceof Error ? t('reports.detailFailed', { msg: apiMsg(e) }) : t('reports.detailFailedPlain'), 'crit')
    current.value = null
  } finally {
    if (mySeq === seq) loadingDetail.value = false
  }
}

// ---------------------------------------------------------------- downloads --
const downloading = ref<'md' | 'json' | 'html' | null>(null)

async function download(kind: 'md' | 'json' | 'html'): Promise<void> {
  if (!selectedDate.value || downloading.value) return
  downloading.value = kind
  try {
    await downloadReport(props.assetId, selectedDate.value, kind)
    toast(t('reports.downloadStarted', { file: `${selectedDate.value}.${kind}` }))
  } catch (e) {
    toast(e instanceof Error ? t('reports.downloadFailed', { msg: apiMsg(e) }) : t('reports.downloadFailedPlain'), 'crit')
  } finally {
    downloading.value = null
  }
}

// --------------------------------------------------------------- generation --
/** TaskProgress `done` fires on EVERY terminal phase (done/failed/timeout) —
 * the list re-fetch picks up new archives on success and stays honest on
 * failure (nothing cached to invalidate, so a plain reload is the refresh). */
function onReportDone(): void {
  if (!current.value && list.value.length) return   // nothing to refresh into
  loadList()
}

onMounted(() => { loadList() })
watch(() => props.assetId, (v, o) => {
  if (!v || v === o) return
  list.value = []
  current.value = null
  selectedDate.value = ''
  loadList()
})
// mid-session re-PIN: retry a read that failed on the expired token
watch(() => rt.authEpoch, () => { if (listError.value) loadList() })
</script>

<template>
  <div class="tr">
    <!-- ─── left: date list ──────────────────────────────────────────────── -->
    <aside class="tr-list">
      <div class="tr-list-head">
        <span class="eyebrow">{{ $t('reports.archive') }}</span>
        <button
          type="button"
          class="tr-reload"
          :disabled="loadingList"
          :aria-label="$t('reports.refresh')"
          @click="loadList"
        >
          <RefreshCw :size="13" :stroke-width="1.5" :class="{ 'tr-spin': loadingList }" />
        </button>
      </div>

      <div v-if="listError" class="tr-list-err">
        <p class="tr-err-msg">{{ listError }}</p>
        <button type="button" class="tr-retry" @click="loadList">{{ $t('common.retry') }}</button>
      </div>

      <EmptyState
        v-else-if="!loadingList && !list.length"
        :label="$t('reports.empty')"
        :hint="$t('reports.emptyHint')"
      />

      <div v-else class="tr-items">
        <button
          v-for="r in list"
          :key="r.date"
          type="button"
          class="tr-item"
          :class="{ 'tr-item-on': selectedDate === r.date }"
          @click="open(r.date)"
        >
          <span class="tr-dot" :class="r.degraded ? 'tr-dot-warn' : 'tr-dot-ok'" aria-hidden="true" />
          <span class="tr-item-body">
            <span class="tr-date mono">{{ r.date }}</span>
            <span class="tr-prov">{{ displayName(r) }}{{ r.degraded ? $t('reports.degradedSuffix') : '' }}</span>
          </span>
        </button>
      </div>
    </aside>

    <!-- ─── right: badge + body + actions ───────────────────────────────── -->
    <section class="tr-view">
      <!-- actions: generation (cyan action) + downloads. The action row sits
           OUTSIDE the `current` gate — on a fresh asset no archive exists yet,
           and the first report must be generable from this tab (the old bug:
           both empty-states pointed at a 生成报告 button that only rendered
           after a report already existed). Downloads stay disabled without a
           selected day; generation is always reachable. -->
      <div v-if="!listError" class="tr-actions">
        <TaskProgress :label="$t('reports.generate')" :run="() => triggerReport(props.assetId)" @done="onReportDone" />
        <div class="tr-dl">
          <button
            type="button"
            class="tr-btn"
            :disabled="!selectedDate || downloading !== null"
            @click="download('md')"
          >
            <Download :size="13" :stroke-width="1.5" />
            <span>{{ downloading === 'md' ? $t('reports.downloading') : $t('reports.downloadMd') }}</span>
          </button>
          <button
            type="button"
            class="tr-btn"
            :disabled="!selectedDate || downloading !== null"
            @click="download('json')"
          >
            <Download :size="13" :stroke-width="1.5" />
            <span>{{ downloading === 'json' ? $t('reports.downloading') : $t('reports.downloadJson') }}</span>
          </button>
          <button
            type="button"
            class="tr-btn"
            :disabled="!selectedDate || downloading !== null"
            @click="download('html')"
          >
            <Download :size="13" :stroke-width="1.5" />
            <span>{{ downloading === 'html' ? $t('reports.downloading') : $t('reports.downloadHtml') }}</span>
          </button>
        </div>
      </div>

      <EmptyState
        v-if="!current && !loadingDetail && !listError"
        :label="$t('reports.noneSelected')"
        :hint="$t('reports.noneSelectedHint')"
      />

      <template v-else-if="current">
        <!-- deterministic provenance (cyan) -->
        <ScopeBadge :meta="current.meta" />

        <!-- AI content (violet frame): the report markdown itself -->
        <ObsPanel :title="$t('reports.body')" :meta="current.date || selectedDate">
          <template #actions>
            <span class="tr-ai-marker">AI</span>
          </template>
          <div v-if="loadingDetail" class="tr-skeleton" aria-hidden="true" />
          <div v-else-if="current.report_md" class="tr-body">
            <MarkdownView :source="current.report_md" />
          </div>
          <EmptyState
            v-else
            :label="$t('reports.noBody')"
            :hint="$t('reports.noBodyHint')"
          >
            <template #icon><FileText :size="18" :stroke-width="1.5" /></template>
          </EmptyState>
        </ObsPanel>
      </template>
    </section>
  </div>
</template>

<style scoped>
.tr {
  display: grid;
  grid-template-columns: 200px minmax(0, 1fr);
  gap: 14px;
  align-items: start;
}

/* ── left list ── */
.tr-list { border: 1px solid var(--line); background: var(--bg1);
  border-radius: var(--r-lg); overflow: hidden; display: flex; flex-direction: column;
  min-width: 0; box-shadow: var(--shadow-md), var(--panel-hi); }
.tr-list-head { display: flex; align-items: center; justify-content: space-between;
  padding: 10px 12px; border-bottom: 1px solid var(--line-soft); }
.tr-reload { display: inline-flex; align-items: center; justify-content: center;
  width: 32px; height: 32px; border: 1px solid var(--line-2); background: var(--bg2);
  color: var(--tx); border-radius: var(--r-pill); cursor: pointer; transition: var(--motion); }
.tr-reload:hover:not(:disabled) { border-color: var(--cyan-dim); color: var(--tx-hi);
  transform: translateY(-1px); }
.tr-reload:disabled { opacity: .55; cursor: default; }
.tr-spin { animation: tr-rot 1s linear infinite; }
@keyframes tr-rot { to { transform: rotate(360deg); } }

.tr-list-err { padding: 14px 12px; display: flex; flex-direction: column; gap: 10px; }
.tr-err-msg { margin: 0; font-size: var(--fs-body); color: var(--tx-dim); line-height: 1.5; }
.tr-retry { border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); padding: 5px 14px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; transition: var(--motion); }
.tr-retry:hover { border-color: var(--cyan-dim); color: var(--tx-hi);
  transform: translateY(-1px); }

.tr-items { display: flex; flex-direction: column; gap: 4px; padding: 8px;
  max-height: 62vh; overflow-y: auto; }
.tr-item {
  display: flex; align-items: flex-start; gap: 10px; padding: 9px 12px;
  border: 0; background: none; border-radius: var(--r-m);
  cursor: pointer; text-align: left; min-height: 44px;
  transition: var(--motion);
}
.tr-item:last-child { border-bottom: 0; }
.tr-item:hover { background: var(--bg2); transform: translateX(2px); }
.tr-item-on { background: var(--cyan-dim); box-shadow: inset 0 0 0 1px var(--cyan-dim); }
.tr-item-on .tr-prov { color: var(--tx); }
.tr-dot { width: 7px; height: 7px; border-radius: 50%; margin-top: 6px; flex-shrink: 0;
  box-shadow: 0 0 6px currentColor; }
.tr-dot-ok { background: var(--ok); color: var(--ok); }
.tr-dot-warn { background: var(--warn); color: var(--warn); }
.tr-item-body { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.tr-date { font-size: 12px; color: var(--tx-hi); font-variant-numeric: tabular-nums; }
.tr-item-on .tr-date { color: var(--cyan); }
.tr-prov { font-size: var(--fs-meta); color: var(--tx-dim);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* ── right view ── */
.tr-view { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.tr-actions { display: flex; align-items: center; justify-content: space-between;
  gap: 12px; flex-wrap: wrap; }
.tr-dl { display: flex; gap: 8px; flex-wrap: wrap; }
.tr-btn {
  display: inline-flex; align-items: center; gap: 7px;
  border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: 12px; padding: 7px 14px; border-radius: var(--r-pill); cursor: pointer;
  letter-spacing: .04em; min-height: 34px; white-space: nowrap; transition: var(--motion); }
.tr-btn:hover:not(:disabled) { background: var(--bg3); border-color: var(--cyan-dim); color: var(--tx-hi);
  transform: translateY(-1px); }
.tr-btn:active:not(:disabled) { transform: scale(0.96); }
.tr-btn:disabled { opacity: .55; cursor: default; transform: none; }

.tr-ai-marker { color: var(--violet); font-weight: 700; letter-spacing: .14em;
  font-size: var(--fs-meta); border: 1px solid var(--violet); border-radius: var(--r-pill); padding: 0 7px; }

/* AI content frame — violet ONLY here (spec: 紫 = AI 解读专属色) */
.tr-view :deep(.panel-frame) { border-color: color-mix(in srgb, var(--violet) 35%, var(--line)); }
.tr-body { padding: 14px 16px 16px; }
.tr-skeleton { height: 320px; background: var(--bg2);
  background-image: linear-gradient(var(--bg3) 12%, transparent 12%);
  background-size: 100% 34px; }

/* breakpoint: tablet→stack (project-wide 899.98px; phone grid = 699.98px,
   detail-tab side rail = 1099.98px; do not invent new widths) */
@media (max-width: 899.98px) {
  .tr { grid-template-columns: 1fr; }
  .tr-items { flex-direction: row; overflow-x: auto; max-height: none; }
  .tr-item { flex-shrink: 0; border-bottom: 0; }
}
</style>

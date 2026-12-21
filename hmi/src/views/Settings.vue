<script setup lang="ts">
// Settings — asset connector configuration followed by three read-only panels.
//  * 服务状态: /api/version (版本/DEMO/资产数/PIN) + /api/health (健康/
//    调度器/心跳/网关/有快照资产数)
//  * 运行观测: /api/stats — provider 成功率/调用数/gated_refusals/MTTA/
//    磁盘/每资产快照数
//  * 运行参数: /api/config 只读 (cron/门禁/PIN/工作区) — an industrial HMI
//    reads first; editing live config happens offline (change + restart)
// The global DEMO banner (red text across the app top when demo=true) is
// wired here per the brief — App.vue passes rt.demo already to the rail's
// vertical flag; this adds the horizontal top banner.
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { fetchConfig, fetchHealth, fetchStats, fetchVersion } from '../api'
import { apiMsg } from '../i18n/apiMsg'
import { useRuntime } from '../stores/runtime'
import { fmtBytes, fmtS, fmtPct } from '../utils/fmt'
import ObsPanel from '../components/ObsPanel.vue'
import LocaleSwitch from '../components/LocaleSwitch.vue'
import EmptyState from '../components/EmptyState.vue'
import ConfigurationManager from '../components/ConfigurationManager.vue'

const rt = useRuntime()
const { t } = useI18n()

const version = ref<Record<string, any> | null>(null)
const health = ref<Record<string, any> | null>(null)
const stats = ref<Record<string, any> | null>(null)
const config = ref<Record<string, any> | null>(null)
const loadError = ref('')
const loading = ref(false)
let loadSeq = 0

async function load(): Promise<void> {
  const mySeq = ++loadSeq
  loading.value = true
  loadError.value = ''
  try {
    // stats is supplementary (a fresh workspace may have nothing to aggregate)
    const [v, h, s, c] = await Promise.all([
      fetchVersion(), fetchHealth(), fetchStats().catch(() => null), fetchConfig(),
    ])
    if (mySeq !== loadSeq) return
    version.value = v || null
    health.value = h || null
    stats.value = s || null
    config.value = c || null
  } catch (e) {
    if (mySeq !== loadSeq) return
    loadError.value = apiMsg(e)
  } finally {
    if (mySeq === loadSeq) loading.value = false
  }
}

onMounted(() => { load() })

// mid-session re-PIN: retry a read that failed on the expired token
watch(() => rt.authEpoch, () => { if (loadError.value) load() })

// 60s refresh: heartbeat age / tick age are the only live numbers here
let timer: number | null = null
onMounted(() => { timer = window.setInterval(load, 60_000) })
onBeforeUnmount(() => { if (timer !== null) window.clearInterval(timer) })

// formatting helpers (fmtBytes/fmtS/fmtPct) come from ../utils/fmt

const providers = computed(() => stats.value?.providers || null)
const alertsMeta = computed(() => stats.value?.alerts || null)
const storage = computed(() => stats.value?.storage || null)
const perAsset = computed<Array<Record<string, any>>>(() => stats.value?.assets || [])
const sched = computed(() => health.value?.scheduler || null)

/** cron strings from config (deep_report_cron / learn_cron) */
const crons = computed(() => [
  { k: 'deep_report_cron', label: t('settings.deepReportCron') },
  { k: 'learn_cron', label: t('settings.learnCron') },
].map((x) => ({ ...x, v: config.value?.[x.k] || t('settings.cronUnset') })))

const PARAM_ROWS = computed(() => [
  { k: 'monitor_interval_s', label: t('settings.monitorInterval'), v: config.value?.monitor_interval_s != null ? `${config.value.monitor_interval_s}s` : '—' },
  { k: 'data_freshness_s', label: t('settings.freshnessGate'), v: config.value?.data_freshness_s != null ? `${config.value.data_freshness_s}s` : '—' },
  { k: 'coverage_threshold', label: t('settings.coverageThreshold'), v: config.value?.coverage_threshold ?? '—' },
  { k: 'max_empty_windows', label: t('settings.maxEmptyWindows'), v: config.value?.max_empty_windows ?? '—' },
  { k: 'learn_gate', label: t('settings.learnGate'), v: (config.value?.learn_gate || '—').toUpperCase() },
  { k: 'memory_conflict_policy', label: t('settings.conflictPolicy'), v: config.value?.memory_conflict_policy || '—' },
  { k: 'hmi_pin_enabled', label: t('settings.pinAccess'), v: config.value?.hmi_pin_enabled ? t('settings.enabled') : t('settings.disabled') },
  { k: 'workspace', label: t('settings.workspacePath'), v: config.value?.workspace || '—' },
])
</script>

<template>
  <div class="page st-page">
    <!-- spec §5.6: demo=true → global red DEMO banner across the app top -->
    <div v-if="rt.demo" class="st-demo-banner" role="status">
      {{ $t('settings.demoBanner') }}
    </div>

    <EmptyState v-if="loadError" :label="$t('settings.loadFailed')" :hint="loadError">
      <button type="button" :disabled="loading" @click="load">
        {{ loading ? $t('settings.retrying') : $t('common.retry') }}
      </button>
    </EmptyState>

    <div v-else class="st-grid">
      <ConfigurationManager />

      <ObsPanel :title="$t('navTitles.settings')" class="settings-lang-panel">
        <div class="lang-row"><LocaleSwitch /></div>
      </ObsPanel>

      <!-- ─── 服务状态 ─────────────────────────────────────────────────────── -->
      <ObsPanel :title="$t('settings.service')">
        <div class="st-cells">
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.version') }}</span>
            <span class="st-v mono">{{ version?.version || '—' }}</span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.health') }}</span>
            <span class="st-v" :style="{ color: health?.status === 'ok' ? 'var(--ok)' : 'var(--warn)' }">
              {{ health?.status === 'ok' ? $t('settings.healthOk') : (health?.status || '—') }}
            </span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.assets') }}</span>
            <span class="st-v mono">
              {{ $t('settings.withSnapshots', { n: health?.assets_with_snapshots ?? '—', total: health?.assets ?? '—' }) }}
            </span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.scheduler') }}</span>
            <span class="st-v" :style="{ color: sched?.running ? 'var(--ok)' : 'var(--crit)' }">
              {{ sched?.running ? $t('settings.running') : $t('settings.stopped') }}
            </span>
            <span v-if="sched?.last_tick_age_s != null" class="st-sub mono">
              {{ $t('settings.lastTick', { n: Math.round(sched.last_tick_age_s) }) }}
            </span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.gateway') }}</span>
            <span class="st-v">{{ health?.gateway || '—' }}</span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.pin') }}</span>
            <span class="st-v">{{ version?.pin_enabled ? $t('settings.enabled') : $t('settings.disabled') }}</span>
          </div>
        </div>
      </ObsPanel>

      <!-- ─── 运行观测 ─────────────────────────────────────────────────────── -->
      <ObsPanel :title="$t('settings.stats')">
        <div class="st-cells">
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.providerSuccess') }}</span>
            <span class="st-v mono" :style="{ color: (providers?.success_rate ?? 0) >= 0.9 ? 'var(--ok)' : 'var(--warn)' }">
              {{ fmtPct(providers?.success_rate) }}</span>
            <span class="st-sub mono">{{ $t('settings.calls', { ok: providers?.ok ?? '—', calls: providers?.calls ?? '—' }) }}</span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.gatedRefusals') }}</span>
            <span class="st-v mono">{{ providers?.gated_refusals ?? '—' }}</span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.mtta') }}</span>
            <span class="st-v mono">{{ fmtS(alertsMeta?.mtta_s) }}</span>
            <span class="st-sub mono">{{ $t('settings.alertsTotal', { total: alertsMeta?.total ?? '—', unacked: alertsMeta?.unacked ?? '—' }) }}</span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.workspace') }}</span>
            <span class="st-v mono">{{ fmtBytes(storage?.workspace_bytes) }}</span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.diskFree') }}</span>
            <span class="st-v mono">{{ fmtBytes(storage?.disk_free_bytes) }}</span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.avgElapsed') }}</span>
            <span class="st-v mono">{{ fmtS(providers?.avg_elapsed_s) }}</span>
          </div>
        </div>

        <div v-if="perAsset.length" class="st-perasset">
          <div v-for="a in perAsset" :key="a.asset_id" class="st-pa-row">
            <span class="st-pa-name">{{ rt.assetById(a.asset_id)?.name || a.asset_id }}</span>
            <span class="st-pa-v mono">{{ $t('settings.snapshots', { n: a.snapshot_count ?? '—', cap: a.snapshot_cap ?? '—' }) }}</span>
            <span class="st-pa-v mono">{{ $t('settings.auditRows', { n: a.runlog_rows ?? '—' }) }}</span>
            <span class="st-pa-v mono">{{ $t('settings.disk', { size: fmtBytes(a.disk_bytes) }) }}</span>
          </div>
        </div>
      </ObsPanel>

      <!-- ─── 运行参数（只读） ─────────────────────────────────────────────── -->
      <ObsPanel :title="$t('settings.params')">
        <div class="st-cells">
          <div v-for="row in PARAM_ROWS" :key="row.k" class="st-cell">
            <span class="st-k">{{ row.label }}</span>
            <span class="st-v mono">{{ row.v }}</span>
          </div>
          <div v-for="c in crons" :key="c.k" class="st-cell">
            <span class="st-k">{{ c.label }}</span>
            <span class="st-v mono">{{ c.v }}</span>
          </div>
        </div>
        <p class="st-note">{{ $t('settings.paramsNote') }}</p>
      </ObsPanel>
    </div>
  </div>
</template>

<style scoped>
.st-page { display: flex; flex-direction: column; gap: 14px; padding: 16px 18px;
  min-height: 0; flex: 1; overflow: hidden auto; }

.st-demo-banner { border: 1px solid var(--crit); background: color-mix(in srgb, var(--crit) 10%, var(--bg1));
  color: var(--crit); font-size: 12px; letter-spacing: .14em; font-weight: 700;
  padding: 8px 14px; border-radius: var(--r-pill); text-align: center; }

.st-grid { display: flex; flex-direction: column; gap: 14px; min-width: 0; }

.st-cells { display: grid; grid-template-columns: repeat(auto-fill, minmax(170px, 1fr));
  gap: 8px; padding: 10px; }
.st-cell { display: flex; flex-direction: column; gap: 3px; padding: 10px 14px;
  background: var(--bg2); border: 1px solid transparent; border-radius: var(--r-m);
  min-width: 0; box-shadow: var(--shadow-xs); transition: var(--motion); }
.st-cell:nth-last-child(-n+1) { border-bottom: 0; }
.st-cell:hover { transform: translateY(var(--hover-lift)); border-color: var(--line-soft);
  box-shadow: var(--shadow-sm); }
.st-k { font-size: var(--fs-meta); letter-spacing: .06em; color: var(--tx-dim); }
.st-v { font-size: var(--fs-emphasis); color: var(--tx-hi); overflow-wrap: anywhere; }
.st-sub { font-size: var(--fs-meta); color: var(--tx-dim); font-variant-numeric: tabular-nums; }

.st-perasset { display: flex; flex-direction: column; gap: 6px; padding: 10px; }
.st-pa-row { display: flex; align-items: baseline; gap: 14px; flex-wrap: wrap;
  padding: 8px 14px; background: var(--bg2); border-radius: var(--r-m);
  box-shadow: var(--shadow-xs); }
.st-pa-row:last-child { border-bottom: 0; }
.st-pa-name { font-size: var(--fs-body); color: var(--tx-hi); min-width: 90px; }
.st-pa-v { font-size: var(--fs-meta); color: var(--tx-dim); font-variant-numeric: tabular-nums; }

.st-note { margin: 0; padding: 8px 14px 10px; font-size: var(--fs-body);
  color: var(--tx-dim); line-height: 1.5; }

/* breakpoint: phone→single-column grid (project-wide 699.98px) */
@media (max-width: 699.98px) {
  .st-cell { border-right: 0; }
}
</style>

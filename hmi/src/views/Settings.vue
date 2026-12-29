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
import { api, setToken, downloadJsonFile } from '../api/http'
import { apiMsg } from '../i18n/apiMsg'
import { useRuntime } from '../stores/runtime'
import { toast } from '../stores/toast'
import { fmtBytes, fmtS, fmtPct } from '../utils/fmt'
import ObsPanel from '../components/ObsPanel.vue'
import LocaleSwitch from '../components/LocaleSwitch.vue'
import EmptyState from '../components/EmptyState.vue'
import ConfigurationManager from '../components/ConfigurationManager.vue'
import NotificationManager from '../components/NotificationManager.vue'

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
  // core panels land as soon as the FAST reads return; /api/stats aggregates
  // the whole ledger and can take 10s+ on a fat workspace — bundling it into
  // the same Promise.all used to hold the credential panel (and the whole
  // page behind the loading state) hostage to the slowest request
  const core = Promise.all([fetchVersion(), fetchHealth(), fetchConfig()])
  const slow = fetchStats().catch(() => null)
  slow.then((s) => { if (mySeq === loadSeq) stats.value = s })
  try {
    const [v, h, c] = await core
    if (mySeq !== loadSeq) return
    version.value = v || null
    health.value = h || null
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

// ── 定位质量（W1）：triage 命中率/拒答/有用率 — 全部来自已落盘账本 ────────────
const triage = computed(() => stats.value?.triage || null)
const triageTotals = computed(() => triage.value?.totals || null)
const triageWeekly = computed<Array<Record<string, any>>>(() => triage.value?.weekly || [])
const triagePerAsset = computed<Array<Record<string, any>>>(() => {
  const m = triage.value?.per_asset || {}
  return Object.keys(m).map((id) => ({ asset_id: id, ...m[id] }))
})
/** 命中率 = 交付卡片（含降级）÷ 全部请求；拒答是诚实行为不是失败 */
function hitRate(q: Record<string, any> | null): string {
  const cards = Number(q?.cards ?? 0)
  const refused = Number(q?.refused ?? 0)
  const total = cards + refused
  return total ? fmtPct(cards / total) : '—'
}
function usefulRate(q: Record<string, any> | null): string {
  return q?.useful_rate != null ? fmtPct(q.useful_rate) : '—'
}

// ── 自监控与磁盘预算（W2）─────────────────────────────────────────────
const budgetMb = computed(() => Number(storage.value?.budget_mb ?? 0))
const budgetSweep = computed(() => storage.value?.budget_sweep || null)
const selfcheckOn = computed(() => Number(config.value?.selfcheck_interval_s ?? 0) > 0)
const budgetUsedPct = computed(() => {
  if (!budgetMb.value || !storage.value?.workspace_bytes) return null
  return storage.value.workspace_bytes / (budgetMb.value * 1024 * 1024)
})

// ── 知识备份与恢复（W3）───────────────────────────────────────────────
const kbBusy = ref(false)
const kbError = ref('')
const kbFile = ref<HTMLInputElement | null>(null)
const kbBundle = ref<Record<string, any> | null>(null)
const kbFileName = ref('')
const kbMode = ref<'replace' | 'merge'>('replace')
const kbOperator = ref('')
const kbConfirmText = ref('')
const kbResult = ref('')
const kbLocked = computed(() => !pinEnabled.value)

async function exportKnowledge(): Promise<void> {
  if (kbBusy.value) return
  kbBusy.value = true
  kbError.value = ''
  try {
    await downloadJsonFile('/api/workspace/knowledge.json', 'oxpecker-knowledge.json')
    toast(t('settings.kbExported'))
  } catch (e) {
    kbError.value = apiMsg(e)
  } finally {
    kbBusy.value = false
  }
}

function pickKnowledgeFile(): void {
  kbError.value = ''
  kbResult.value = ''
  kbFile.value?.click()
}

async function onKnowledgeFile(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''  // allow re-picking the same file
  if (!file) return
  kbError.value = ''
  kbResult.value = ''
  try {
    const parsed = JSON.parse(await file.text())
    if (parsed?.format !== 'oxpecker-knowledge-backup' || !parsed?.assets) {
      kbError.value = t('settings.kbBadFile')
      return
    }
    kbBundle.value = parsed
    kbFileName.value = file.name
    kbConfirmText.value = ''
  } catch {
    kbError.value = t('settings.kbBadFile')
  }
}

function cancelRestore(): void {
  kbBundle.value = null
  kbFileName.value = ''
  kbConfirmText.value = ''
  kbOperator.value = ''
}

async function confirmRestore(): Promise<void> {
  if (kbBusy.value || !kbBundle.value) return
  // replace 是破坏性操作：需要签名 + 显式输入确认词（双重确认，同全场确认约束）
  if (!kbOperator.value.trim()) { kbError.value = t('settings.kbOperatorRequired'); return }
  if (kbMode.value === 'replace' && kbConfirmText.value.trim() !== t('settings.kbConfirmWord')) {
    kbError.value = t('settings.kbConfirmMismatch')
    return
  }
  kbBusy.value = true
  kbError.value = ''
  try {
    const r = await api.post<{ restored: Record<string, any> }>('/api/workspace/knowledge/restore', {
      bundle: kbBundle.value, mode: kbMode.value, operator: kbOperator.value.trim(),
    })
    const n = Object.keys(r?.restored || {}).length
    kbResult.value = t('settings.kbRestored', { n })
    toast(t('settings.kbRestored', { n }))
    cancelRestore()
  } catch (e) {
    kbError.value = apiMsg(e)
  } finally {
    kbBusy.value = false
  }
}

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

// ── 访问安全：PIN 轮换 + 退出登录（单用户 B/S 会话吊销）─────────────────────
const pinEnabled = computed(() => Boolean(config.value?.hmi_pin_enabled))
const pinShort = computed(() => Boolean(config.value?.hmi_pin_short))
const secCurrent = ref('')
const secNew = ref('')
const secConfirm = ref('')
const secBusy = ref(false)
const secError = ref('')

async function changePin(): Promise<void> {
  if (secBusy.value) return
  secError.value = ''
  if (secNew.value !== secConfirm.value) {
    secError.value = t('settings.secMismatch')
    return
  }
  secBusy.value = true
  try {
    const r = await api.post<{ token?: string }>('/api/auth/change-pin', {
      current_pin: secCurrent.value, new_pin: secNew.value,
    })
    // the caller's session survives via the fresh-generation token; every
    // other session (and open SSE) is revoked server-side
    setToken(r?.token || '')
    rt.authEpoch++
    rt.startStreams()
    secCurrent.value = secNew.value = secConfirm.value = ''
    toast(t('settings.secChanged'))
    // refresh the credential panel NOW: /api/config is instant, while the
    // full load() bundles /api/stats which scans the ledger and can take
    // 10s+ on a fat workspace — the weak-PIN warning must not outlive the
    // rotation that fixed it
    try {
      const c = await fetchConfig()
      if (c) config.value = c
    } catch { /* the full load below surfaces any real error */ }
    await load()
  } catch (e) {
    // a request that raced the rotation surfaces "session revoked" — but OUR
    // session just renewed; showing it here would read as a failed change
    secError.value = (e as { code?: string })?.code === 'http_session_revoked'
      ? '' : apiMsg(e)
  } finally {
    secBusy.value = false
  }
}

async function logout(): Promise<void> {
  if (secBusy.value) return
  secBusy.value = true
  try {
    await api.post('/api/auth/logout')
  } catch { /* revocation is server-side; a network error still logs us out locally */ }
  // drop the token and re-enter the PIN gate through the shell's 401 flow
  rt.stopStreams()
  setToken('')
  // the shell's watch opens the gate on the false→true edge; pinRequired may
  // still be true from the login flow, so cycle it to guarantee the edge
  rt.pinRequired = false
  rt.pinRequired = true
  secBusy.value = false
}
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

      <NotificationManager />

      <ObsPanel :title="$t('navTitles.settings')" class="settings-lang-panel">
        <div class="lang-row"><LocaleSwitch /></div>
      </ObsPanel>

      <!-- ─── 访问安全（单用户 B/S：PIN 轮换 + 会话吊销）───────────────────── -->
      <ObsPanel :title="$t('settings.secTitle')" class="settings-sec-panel">
        <div class="sec-body">
          <p class="sec-note">{{ $t('settings.secNote') }}</p>
          <template v-if="pinEnabled">
            <p v-if="pinShort" class="sec-warn" role="alert">{{ $t('settings.secWeakPin') }}</p>
            <div class="sec-form">
              <label class="sec-field">
                <span class="sec-label">{{ $t('settings.secCurrent') }}</span>
                <input v-model="secCurrent" type="password" class="sec-input mono"
                       autocomplete="current-password" :disabled="secBusy" />
              </label>
              <label class="sec-field">
                <span class="sec-label">{{ $t('settings.secNew') }}</span>
                <input v-model="secNew" type="password" class="sec-input mono"
                       autocomplete="new-password" :disabled="secBusy" />
              </label>
              <label class="sec-field">
                <span class="sec-label">{{ $t('settings.secConfirm') }}</span>
                <input v-model="secConfirm" type="password" class="sec-input mono"
                       autocomplete="new-password" :disabled="secBusy"
                       @keydown.enter.prevent="changePin" />
              </label>
            </div>
            <p v-if="secError" class="sec-error">{{ secError }}</p>
            <div class="sec-actions">
              <button type="button" class="sec-btn sec-btn-primary sec-change"
                      :disabled="secBusy || !secCurrent || !secNew || !secConfirm"
                      @click="changePin">
                {{ secBusy ? $t('settings.secChanging') : $t('settings.secChange') }}
              </button>
              <button type="button" class="sec-btn sec-logout" :disabled="secBusy" @click="logout">
                {{ $t('settings.secLogout') }}
              </button>
            </div>
            <p class="sec-hint">{{ $t('settings.secLogoutHint') }}</p>
          </template>
          <p v-else class="sec-hint">{{ $t('settings.secDisabled') }}</p>
        </div>
      </ObsPanel>

      <!-- ─── 知识备份与恢复（W3）───────────────────────────────────── -->
      <ObsPanel :title="$t('settings.kbTitle')">
        <div class="kb-body">
          <p class="kb-note">{{ $t('settings.kbNote') }}</p>
          <p v-if="kbLocked" class="kb-hint">{{ $t('settings.kbLocked') }}</p>
          <template v-else>
            <div class="kb-actions">
              <button type="button" class="sec-btn sec-btn-primary" :disabled="kbBusy" @click="exportKnowledge">
                {{ kbBusy ? $t('settings.kbWorking') : $t('settings.kbExport') }}
              </button>
              <button type="button" class="sec-btn" :disabled="kbBusy" @click="pickKnowledgeFile">
                {{ $t('settings.kbImport') }}
              </button>
              <input ref="kbFile" type="file" accept="application/json,.json" class="kb-file"
                     :aria-label="$t('settings.kbImport')" @change="onKnowledgeFile" />
            </div>
            <div v-if="kbBundle" class="kb-restore">
              <p class="kb-picked mono">{{ $t('settings.kbPicked', { file: kbFileName, n: Object.keys(kbBundle.assets || {}).length }) }}</p>
              <div class="kb-modes" role="radiogroup" :aria-label="$t('settings.kbModeLabel')">
                <label class="kb-mode">
                  <input v-model="kbMode" type="radio" value="replace" :disabled="kbBusy" />
                  <span>{{ $t('settings.kbModeReplace') }}</span>
                </label>
                <label class="kb-mode">
                  <input v-model="kbMode" type="radio" value="merge" :disabled="kbBusy" />
                  <span>{{ $t('settings.kbModeMerge') }}</span>
                </label>
              </div>
              <p class="kb-hint">{{ kbMode === 'replace' ? $t('settings.kbReplaceHint') : $t('settings.kbMergeHint') }}</p>
              <div class="kb-form">
                <label class="sec-field">
                  <span class="sec-label">{{ $t('settings.kbOperator') }}</span>
                  <input v-model="kbOperator" class="sec-input" maxlength="64" :disabled="kbBusy" />
                </label>
                <label v-if="kbMode === 'replace'" class="sec-field">
                  <span class="sec-label">{{ $t('settings.kbConfirmLabel', { word: $t('settings.kbConfirmWord') }) }}</span>
                  <input v-model="kbConfirmText" class="sec-input" :disabled="kbBusy"
                         @keydown.enter.prevent="confirmRestore" />
                </label>
              </div>
              <div class="kb-actions">
                <button type="button" class="sec-btn sec-btn-primary" :disabled="kbBusy" @click="confirmRestore">
                  {{ kbBusy ? $t('settings.kbWorking') : $t('settings.kbRestore') }}
                </button>
                <button type="button" class="sec-btn" :disabled="kbBusy" @click="cancelRestore">
                  {{ $t('common.cancel') }}
                </button>
              </div>
            </div>
            <p v-if="kbError" class="sec-error" role="alert">{{ kbError }}</p>
            <p v-if="kbResult" class="kb-ok" role="status">{{ kbResult }}</p>
          </template>
        </div>
      </ObsPanel>

      <!-- ─── 服务状态 ───────────────────────────────────────────── -->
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
            <span v-if="budgetMb" class="st-sub mono" :style="{ color: (budgetUsedPct ?? 0) > 1 ? 'var(--crit)' : 'var(--tx-dim)' }">
              {{ $t('settings.budgetUsed', { pct: fmtPct(budgetUsedPct), cap: budgetMb }) }}
            </span>
            <span v-else class="st-sub">{{ $t('settings.budgetOff') }}</span>
            <span v-if="budgetSweep?.removed" class="st-sub mono">
              {{ $t('settings.budgetPruned', { n: budgetSweep.removed }) }}
            </span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.diskFree') }}</span>
            <span class="st-v mono">{{ fmtBytes(storage?.disk_free_bytes) }}</span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.avgElapsed') }}</span>
            <span class="st-v mono">{{ fmtS(providers?.avg_elapsed_s) }}</span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.selfcheck') }}</span>
            <span class="st-v" :style="{ color: selfcheckOn ? 'var(--ok)' : 'var(--tx-dim)' }">
              {{ selfcheckOn ? $t('settings.selfcheckOn', { n: config?.selfcheck_interval_s }) : $t('settings.selfcheckOff') }}
            </span>
            <span v-if="selfcheckOn" class="st-sub mono">
              {{ $t('settings.selfcheckDetail', { pct: fmtPct(config?.selfcheck_llm_success_min), q: config?.selfcheck_queue_max }) }}
            </span>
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

      <!-- 定位质量（W1）：命中率/拒答/有用率，按周与按资产的量化基线 -->
      <ObsPanel :title="$t('settings.tqTitle')">
        <div class="st-cells">
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.tqHit') }}</span>
            <span class="st-v mono">{{ hitRate(triageTotals) }}</span>
            <span class="st-sub mono">{{ $t('settings.tqCards', { n: triageTotals?.cards ?? 0, degraded: triageTotals?.degraded ?? 0 }) }}</span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.tqRefused') }}</span>
            <span class="st-v mono">{{ triageTotals?.refused ?? 0 }}</span>
            <span class="st-sub">{{ $t('settings.tqRefusedHint') }}</span>
          </div>
          <div class="st-cell">
            <span class="st-k">{{ $t('settings.tqUseful') }}</span>
            <span class="st-v mono">{{ usefulRate(triageTotals) }}</span>
            <span class="st-sub mono">{{ $t('settings.tqVotes', { useful: triageTotals?.useful ?? 0, votes: triageTotals?.votes ?? 0 }) }}</span>
          </div>
        </div>
        <div v-if="triageWeekly.length" class="st-perasset">
          <div v-for="w in triageWeekly" :key="w.week" class="st-pa-row">
            <span class="st-pa-name mono">{{ w.week }}</span>
            <span class="st-pa-v mono">{{ $t('settings.tqWeekRow', { hit: hitRate(w), refused: w.refused ?? 0, useful: usefulRate(w), votes: w.votes ?? 0 }) }}</span>
          </div>
        </div>
        <div v-if="triagePerAsset.length" class="st-perasset">
          <div v-for="a in triagePerAsset" :key="a.asset_id" class="st-pa-row">
            <span class="st-pa-name">{{ rt.assetById(a.asset_id)?.name || a.asset_id }}</span>
            <span class="st-pa-v mono">{{ $t('settings.tqWeekRow', { hit: hitRate(a), refused: a.refused ?? 0, useful: usefulRate(a), votes: a.votes ?? 0 }) }}</span>
          </div>
        </div>
        <p class="st-note">{{ $t('settings.tqNote') }}</p>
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
.st-cell:hover { border-color: var(--line-soft);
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

/* ── 访问安全面板 ── */
.sec-body { display: flex; flex-direction: column; gap: 10px; padding: 10px 14px 14px; }
.sec-note { margin: 0; font-size: var(--fs-body); color: var(--tx-dim); line-height: 1.5; }
.sec-warn { margin: 0; padding: 8px 12px; border: 1px solid var(--warn);
  border-radius: var(--r-m); color: var(--warn); font-size: var(--fs-body);
  background: color-mix(in srgb, var(--warn) 8%, transparent); }
.sec-form { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; }
.sec-field { display: flex; flex-direction: column; gap: 5px; min-width: 0; }
.sec-label { font-size: var(--fs-meta); color: var(--tx); font-weight: 600; letter-spacing: .06em; }
.sec-input { width: 100%; height: 38px; box-sizing: border-box;
  border: 1px solid var(--line-2); border-radius: var(--r-pill);
  background: var(--bg2); color: var(--tx-hi); padding: 6px 14px;
  transition: border-color .15s var(--ease-out); }
.sec-input:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }
.sec-input:disabled { opacity: .55; }
.sec-error { margin: 0; color: var(--crit); font-size: var(--fs-body); }
.sec-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.sec-btn { min-height: 36px; padding: 6px 16px; border: 1px solid var(--line);
  border-radius: var(--r-pill); background: transparent; color: var(--tx);
  cursor: pointer; transition: var(--motion); }
.sec-btn:hover:not(:disabled) { background: var(--bg2); border-color: var(--line-2); }
.sec-btn:active:not(:disabled) { transform: scale(0.96); }
.sec-btn:disabled { opacity: .55; cursor: not-allowed; }
.sec-btn-primary { border-color: rgba(70, 226, 219, .35); background: var(--cyan-dim); color: var(--cyan); }
.sec-logout { border-color: color-mix(in srgb, var(--crit) 40%, var(--line)); color: var(--crit); }
.sec-hint { margin: 0; font-size: var(--fs-meta); color: var(--tx-dim); line-height: 1.5; }

/* ── 知识备份与恢复面板（W3）── */
.kb-body { display: flex; flex-direction: column; gap: 10px; padding: 10px 14px 14px; }
.kb-note { margin: 0; font-size: var(--fs-body); color: var(--tx-dim); line-height: 1.5; }
.kb-hint { margin: 0; font-size: var(--fs-meta); color: var(--tx-dim); line-height: 1.5; }
.kb-actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.kb-file { display: none; }
.kb-restore { display: flex; flex-direction: column; gap: 10px; padding: 10px 12px;
  background: var(--bg2); border: 1px solid var(--line-soft); border-radius: var(--r-m); }
.kb-picked { margin: 0; font-size: var(--fs-body); color: var(--tx-hi); overflow-wrap: anywhere; }
.kb-modes { display: flex; gap: 16px; flex-wrap: wrap; }
.kb-mode { display: inline-flex; align-items: center; gap: 6px; font-size: var(--fs-body);
  color: var(--tx); cursor: pointer; }
.kb-mode input { accent-color: var(--cyan); }
.kb-form { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; }
.kb-ok { margin: 0; color: var(--ok); font-size: var(--fs-body); }

/* breakpoint: phone→single-column grid (project-wide 699.98px) */
@media (max-width: 699.98px) {
  .st-cell { border-right: 0; }
}
</style>

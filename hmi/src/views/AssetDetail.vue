<!-- AssetDetail `/asset/:assetId` (spec §5.2) — the asset shell:
       breadcrumb (总览 / ID) + 设备名 + VerdictFrame(state · trust) +
       one mono gate-fact row (样本数 / 覆盖率 / 数据年龄) +
       [立即采集] (POST run-now, sync await + loading + toast + refresh) +
       [问 AI] (opens the global QaDrawer with THIS asset id — root fix A) +
       the tab bar 实时 | 历史 | 报告(计数徽标) | 知识 | 设置.

     Tab bodies: TabLive is fully wired here; 历史/报告/知识/设置 are stubs for
     Task 7. The no-param route `/asset` picks the first known asset client-side
     (the router deliberately does not bake a fake :assetId into the URL). -->
<script setup lang="ts">
import { computed, inject, nextTick, onMounted, provide, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ChevronLeft, ChevronRight, MessageSquare, RefreshCw } from '@lucide/vue'
import {
  SelectContent, SelectItem, SelectItemIndicator, SelectItemText, SelectRoot,
  SelectTrigger, SelectValue, SelectViewport,
} from 'reka-ui'
import { useRuntime, type AssetCard, type SnapshotPayload } from '../stores/runtime'
import { fetchReports, runNow } from '../api'
import { levelMeta, stateMeta, trustMeta, levelLabel, trustLabel as trustLabelRaw, type AlertLevel, type AssetState, type TrustLevel } from '../theme/meta'
import { localizeConditionText } from '../copy'
import { toast } from '../stores/toast'
import VerdictFrame from '../components/VerdictFrame.vue'
import StateDot from '../components/StateDot.vue'
import ObsPanel from '../components/ObsPanel.vue'
import EmptyState from '../components/EmptyState.vue'
import { createRequestSequence } from '../utils/requestSequence'
import TabLive from './asset/TabLive.vue'
import TabHistory from './asset/TabHistory.vue'
import TabReports from './asset/TabReports.vue'
import TabKnowledge from './asset/TabKnowledge.vue'
import TabSettings from './asset/TabSettings.vue'
import InfoTip from '../components/InfoTip.vue'
import { i18n } from '../i18n'
import { apiMsg } from '../i18n/apiMsg'

const route = useRoute()
const router = useRouter()
const rt = useRuntime()

// --------------------------------------------------------------- asset id --
// route param wins; `/asset` (no param) resolves the first known card and
// replaces the URL so refresh/deep-link keeps working.
const assetId = ref<string>(String(route.params.assetId || ''))
const resolving = ref(false)   // `/asset` with no cards yet — wait for loadOverview

watch(() => route.params.assetId, (v) => {
  // a param change on the SAME route component must reload the page data
  if (v && v !== assetId.value) assetId.value = String(v)
})

// `/asset` → first card once the registry arrives (also covers the direct
// deep-link race where the view mounts before loadOverview resolves)
watch([() => rt.overviewCards.length, () => route.params.assetId], () => {
  const p = route.params.assetId
  if (p) return
  if (!rt.overviewCards.length) return
  const first = rt.overviewCards[0].asset_id
  if (first && first !== assetId.value) {
    assetId.value = first
    router.replace({ path: `/asset/${first}` })
  }
}, { immediate: true })

const known = computed(() => !!rt.assetById(assetId.value))

// ------------------------------------------------------ asset switcher --
// fleet order = overviewCards' current order (backend render order). The rail's
// 资产 entry lands on /asset (no param) → resolves first card; from there the
// ◀ ▶ + dropdown switch without a detour back to the overview.
const orderedCards = computed(() => rt.overviewCards)
const fleetIndex = computed(() =>
  orderedCards.value.findIndex((c) => c.asset_id === assetId.value))

// dropdown filter: large fleets need retrieval, not a wall of items. The
// filter resets each time the dropdown opens (a stale query is a trap — the
// current asset may be filtered out and the highlight looks broken).
const assetFilter = ref('')
const filteredCards = computed(() => {
  const q = assetFilter.value.trim().toLowerCase()
  if (!q) return orderedCards.value
  return orderedCards.value.filter((c) =>
    c.name.toLowerCase().includes(q) || c.asset_id.toLowerCase().includes(q))
})

// dropdown v-model: staging the pick before navigating (SelectItem value must be
// a string; navigating inside a SelectItem click handler is racy, so we let the
// model change, then push the URL from a watcher).
//
// watch ONLY the staging ref — never a combined [selectedAsset, assetId] source.
// The route param and this ref are two INDEPENDENT writers to the SAME slot: a
// programmatic nav (◀▶ buttons, /asset deep-link) changes assetId while
// selectedAsset is still the old value; a combined watcher would then see a
// "mismatch" and re-push to the STALE asset, bouncing the just-arrived nav back
// (UI looked stuck, and the assetId ping-pong re-rendered the view every frame,
// making the hovered element swap and the cursor flicker).
const selectedAsset = ref(assetId.value)
watch(selectedAsset, () => {
  if (selectedAsset.value && selectedAsset.value !== assetId.value) {
    router.push({ path: `/asset/${selectedAsset.value}` })
  }
})

/** jump to a neighbor asset, wrapping around the fleet list */
function stepAsset(delta: number) {
  const n = orderedCards.value.length
  if (!n) return
  const i = fleetIndex.value
  if (i < 0) { router.push({ path: `/asset/${orderedCards.value[0].asset_id}` }); return }
  const next = orderedCards.value[(i + delta + n) % n]
  router.push({ path: `/asset/${next.asset_id}` })
}

/** asset state → stateMeta color (backend vocab maps onto the design system) */
function stateColorOf(c: AssetCard): string {
  const st = (c.runtime?.state || '') as AssetState
  return stateMeta[st]?.color || stateMeta.unknown.color
}

// ----------------------------------------------------------- verdict header --
const card = computed(() => rt.assetById(assetId.value))
const live = computed<SnapshotPayload | null>(() => rt.liveFor(assetId.value) || null)

const displayName = computed(() => card.value?.name || assetId.value)
const kind = computed(() => card.value?.kind || '')
const kindLabel = computed(() => {
  const k = kind.value
  const key = k && i18n.global.te(`asset.kind.${k}`) ? `asset.kind.${k}` : ''
  return key ? i18n.global.t(key) : (k || '')
})

const stateOf = computed<AssetState>(() => {
  const s = (live.value?.status || card.value?.runtime.state) || ''
  return stateMeta[s as AssetState] ? (s as AssetState) : 'unknown'
})

const levelOf = computed<AlertLevel>(() => {
  const lv = (live.value?.overall_level || card.value?.runtime.overall_level) || ''
  if (lv === 'warn') return 'warn'
  if (lv === 'critical' || lv === 'crit') return 'crit'
  return 'ok'
})

// trust vocabulary full|partial|low|none → TrustLevel high|medium|low
const TRUST_LEVEL: Record<string, TrustLevel> = {
  full: 'high', partial: 'medium', low: 'low', none: 'low',
}
const trustOf = computed<TrustLevel>(() =>
  TRUST_LEVEL[live.value?.trust || card.value?.runtime.trust || 'none'] || 'low')

// the reticle renders the ALARM verdict word (warn/严重/正常) — state dot keeps
// the machine state separate so "healthy but alarm-level warn" stays legible
const verdictColor = computed(() => levelMeta[levelOf.value].color)
const verdictWord = computed(() => levelLabel(levelOf.value))

const stateReason = computed(() =>
  localizeConditionText(
    (card.value?.runtime as { state_reason?: string } | undefined)?.state_reason
    || live.value?.headline,
  ))

// --------------------------------------------------------- gate fact row (mono) --
const sampleCount = computed(() =>
  live.value?.sample_count ?? card.value?.runtime.sample_count ?? 0)
const coveragePct = computed(() => {
  const v = live.value?.coverage ?? card.value?.runtime.coverage ?? 0
  return Math.round(Math.min(Math.max((v || 0) * 100, 0), 100))
})
const windowEnd = computed(() =>
  live.value?.window_end || card.value?.runtime.window_end || '')
const dataAge = computed(() => {
  if (!windowEnd.value) return '—'
  const t = new Date(windowEnd.value).getTime()
  if (!Number.isFinite(t)) return '—'
  // t is epoch MS, rt.nowSec is epoch SECONDS — fold the delta back to seconds
  // before the s/m/h/d ladder. A raw ms delta against second thresholds made
  // 2-minute-old data read as "1d" (age inflated 1000x; the stale color was
  // computed correctly, so the row lied while looking healthy).
  const s = Math.max(0, Math.floor((rt.nowSec * 1000 - t) / 1000))
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m`
  if (s < 86400) return `${Math.floor(s / 3600)}h`
  return `${Math.floor(s / 86400)}d`
})
/** data age past the freshness gate → the age cell reads warn (事实行不撒谎) */
const ageStale = computed(() => {
  const t = windowEnd.value ? new Date(windowEnd.value).getTime() : 0
  if (!t || !rt.dataFreshnessS) return false
  return rt.nowSec * 1000 - t > rt.dataFreshnessS * 1000
})

// ---------------------------------------------------------------- report tab badge --
// 报告(N) — the count of ARCHIVED report days, fetched once per asset.
const reportCount = ref<number | null>(null)

// seq guard: a slow report list for asset A must not become asset B's badge
const reportCountSequence = createRequestSequence()
async function loadReportCount() {
  const mySeq = reportCountSequence.next()
  const asset = assetId.value
  reportCount.value = null
  if (!asset) return
  try {
    const rows = await fetchReports(asset)
    if (!reportCountSequence.isCurrent(mySeq) || asset !== assetId.value) return
    reportCount.value = Array.isArray(rows) ? rows.length : 0
  } catch {
    if (!reportCountSequence.isCurrent(mySeq) || asset !== assetId.value) return
    reportCount.value = 0   // badge shows 0 rather than lying about the count
  }
}

// -------------------------------------------------------------------- tabs --
// tab labels are i18n keys resolved at render time (asset.tabs.*)
const TABS = [
  { key: 'live', labelKey: 'asset.tabs.live', icon: 'radar' },
  { key: 'history', labelKey: 'asset.tabs.history', icon: 'history' },
  { key: 'reports', labelKey: 'asset.tabs.reports', icon: 'reports' },
  { key: 'knowledge', labelKey: 'asset.tabs.knowledge', icon: 'knowledge' },
  { key: 'settings', labelKey: 'asset.tabs.settings', icon: 'settings' },
] as const

type TabKey = typeof TABS[number]['key']
const activeTab = ref<TabKey>('live')

// gotoTab(tabKey) — provided so tab-body children (TabLive's AI card 查看报告
// button) can jump to a sibling tab without a route-level deep link. Cast to
// (tab: string) for the inject contract; invalid keys land on the fallback in
// the setter below.
provide('gotoTab', (tab: string) => {
  const hit = TABS.find((t) => t.key === tab)
  if (hit) activeTab.value = hit.key
})

function onTabKeydown(event: KeyboardEvent): void {
  const tab = event.target instanceof HTMLElement
    ? event.target.closest<HTMLButtonElement>('[role="tab"]')
    : null
  if (!tab) return
  const current = TABS.findIndex((item) => item.key === tab.dataset.tabKey)
  if (current < 0) return
  let next = current
  if (event.key === 'ArrowRight' || event.key === 'ArrowDown') next = (current + 1) % TABS.length
  else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') next = (current - 1 + TABS.length) % TABS.length
  else if (event.key === 'Home') next = 0
  else if (event.key === 'End') next = TABS.length - 1
  else return
  const tablist = event.currentTarget
  event.preventDefault()
  activeTab.value = TABS[next].key
  void nextTick(() => {
    if (tablist instanceof HTMLElement) {
      tablist.querySelectorAll<HTMLButtonElement>('[role="tab"]')[next]?.focus()
    }
  })
}

// ---------------------------------------------------------------- 立即采集 --
const running = ref(false)
// bumped after a successful manual run so TabLive reloads its history even if
// the SSE tick hasn't landed yet (prop-driven, no window event plumbing)
const runRefreshTick = ref(0)

async function onRunNow() {
  if (!assetId.value || running.value) return
  running.value = true
  try {
    const snap = await runNow(assetId.value)
    void snap
    toast(i18n.global.t('asset.collectDone', { name: displayName.value }))
    runRefreshTick.value++
  } catch (e) {
    toast(i18n.global.t('errors.collectFailed', { msg: apiMsg(e) }), 'crit')
  } finally {
    running.value = false
  }
}

// ---------------------------------------------------------------- 问 AI --
const openQa = inject<(assetId?: string) => void>('openQa', () => {})
function onAskAi() {
  openQa(assetId.value)   // drawer carries THIS asset's context (fix A)
}

// ---------------------------------------------------------------- lifecycle --
onMounted(() => {
  if (!assetId.value) resolving.value = true
  loadReportCount()
})

watch(assetId, () => {
  loadReportCount()
  selectedAsset.value = assetId.value   // keep dropdown in sync on any nav
  activeTab.value = 'live'   // a different asset starts on 实时 again
})
</script>

<template>
  <div class="ad">
    <!-- ─── breadcrumb + asset switcher ─────────────────────────────────────── -->
    <nav class="crumb" :aria-label="$t('asset.breadcrumb')">
      <div class="crumb-trail">
        <button type="button" class="crumb-link" @click="router.push({ name: 'overview' })">{{ $t("navTitles.overview") }}</button>
        <span class="crumb-sep">/</span>
        <span class="crumb-cur mono">{{ assetId || '…' }}</span>
      </div>

      <div v-if="orderedCards.length" class="crumb-switch">
        <button
          type="button" class="asw-btn" :disabled="orderedCards.length <= 1"
          :aria-label="$t('asset.prevAsset')" :title="$t('asset.prevAsset')"
          @click="stepAsset(-1)"
        ><ChevronLeft :size="14" :stroke-width="1.5" /></button>

        <SelectRoot v-model="selectedAsset" @update:open="(o: boolean) => { if (o) assetFilter = '' }">
          <SelectTrigger class="asw-sel" :aria-label="$t('asset.switchAsset')">
            <span class="asw-dot" :style="{ background: stateColorOf(rt.assetById(assetId) as AssetCard) }" />
            <SelectValue :placeholder="displayName" />
          </SelectTrigger>
          <SelectContent class="asw-pop" position="popper" :side-offset="4">
            <!-- filter row: sits OUTSIDE the scrolling viewport so it stays
                 visible while the fleet list pages underneath -->
            <!-- stopPropagation shields the filter input from reka's typeahead
                 nav — but Escape must REACH reka to close the popup, so only
                 swallow non-Escape keys (bug: popup stuck open while the
                 operator's cursor sat in the search box) -->
            <div
              class="asw-filter"
              @keydown="(e: KeyboardEvent) => { if (e.key !== 'Escape') e.stopPropagation() }"
            >
              <input
                v-model="assetFilter"
                class="asw-filter-input"
                type="search"
                inputmode="search"
                :aria-label="$t('asset.filterAssets')"
                :placeholder="$t('asset.filterPlaceholder', { n: orderedCards.length })"
              >
              <button
                v-if="assetFilter" type="button"
                class="asw-filter-clear"
                :aria-label="$t('asset.clearFilter')"
                @click="assetFilter = ''"
              >×</button>
            </div>
            <SelectViewport class="asw-viewport">
              <SelectItem
                v-for="c in filteredCards" :key="c.asset_id"
                :value="c.asset_id" class="asw-item"
              >
                <span class="asw-dot" :style="{ background: stateColorOf(c) }" />
                <SelectItemText>{{ c.name }}</SelectItemText>
                <SelectItemIndicator class="asw-check">✓</SelectItemIndicator>
              </SelectItem>
              <div v-if="!filteredCards.length" class="asw-no-match">{{ $t('asset.noAssetsMatch', { q: assetFilter.trim() }) }}</div>
            </SelectViewport>
          </SelectContent>
        </SelectRoot>

        <button
          type="button" class="asw-btn" :disabled="orderedCards.length <= 1"
          :aria-label="$t('asset.nextAsset')" :title="$t('asset.nextAsset')"
          @click="stepAsset(1)"
        ><ChevronRight :size="14" :stroke-width="1.5" /></button>
      </div>
    </nav>

    <!-- ─── verdict header ─────────────────────────────────────────────────── -->
    <template v-if="assetId && (known || live)">
      <header class="head">
        <div class="head-main">
          <div class="head-name-row">
            <StateDot :state="stateOf" :glow="stateOf === 'critical' || stateOf === 'offline'" />
            <h1 class="head-name">{{ displayName }}</h1>
            <span v-if="kind" class="eyebrow head-kind">{{ kindLabel }}</span>
          </div>

          <div class="head-verdict">
            <VerdictFrame :color="verdictColor">
              <span class="vf-word" :style="{ color: verdictColor }">{{ verdictWord }}</span>
              <InfoTip term="level" class="vf-tip" />
              <span class="vf-sep">·</span>
              <span class="vf-trust mono" :style="{ color: trustMeta[trustOf].color }">
                {{ $t("qa.trust") }} {{ trustLabelRaw(trustOf) }}
              </span>
              <InfoTip term="trust" class="vf-tip" />
            </VerdictFrame>
            <span v-if="stateReason" class="head-reason">{{ stateReason }}</span>
          </div>

          <!-- 门禁事实行 (mono) -->
          <div class="facts mono">
            <span class="fact"><span class="fact-k">{{ $t("asset.samples") }}</span><span class="fact-v">{{ sampleCount }}</span></span>
            <span class="fact-sep" />
            <span class="fact">
              <span class="fact-k">{{ $t("coverage.titleShort") }}</span><span class="fact-v">{{ coveragePct }}%</span>
              <InfoTip term="coverage" class="vf-tip" />
            </span>
            <span class="fact-sep" />
            <span class="fact">
              <span class="fact-k">{{ $t("asset.dataAge") }}</span>
              <span class="fact-v" :class="{ 'fact-stale': ageStale }">{{ dataAge }}</span>
              <InfoTip term="dataAge" class="vf-tip" />
            </span>
          </div>
        </div>

        <div class="head-actions">
          <button type="button" class="btn" :disabled="running" @click="onRunNow">
            <RefreshCw :size="14" :stroke-width="1.5" :class="{ 'spin': running }" />
            <span>{{ running ? $t('asset.collecting') : $t('asset.collectNow') }}</span>
          </button>
          <button type="button" class="btn btn-ai" @click="onAskAi">
            <MessageSquare :size="14" :stroke-width="1.5" />
            <span>{{ $t("overview.askAi") }}</span>
          </button>
        </div>
      </header>

      <!-- ─── tab bar ────────────────────────────────────────────────────────── -->
      <nav class="tabs" role="tablist" :aria-label="$t('asset.viewsAria')" @keydown="onTabKeydown">
        <button
          v-for="t in TABS"
          :key="t.key"
          type="button"
          class="tab"
          role="tab"
          :data-tab-key="t.key"
          :id="`asset-tab-${t.key}`"
          :tabindex="activeTab === t.key ? 0 : -1"
          :aria-selected="activeTab === t.key"
          :aria-controls="activeTab === t.key ? `asset-panel-${t.key}` : undefined"
          :class="{ 'tab-on': activeTab === t.key }"
          @click="activeTab = t.key"
        >
          <span class="tab-label">{{ $t(t.labelKey) }}</span>
          <span v-if="t.key === 'reports' && reportCount" class="tab-badge mono">{{ reportCount }}</span>
        </button>
      </nav>

      <!-- ─── tab body ───────────────────────────────────────────────────────── -->
      <!-- keyed wrapper: remounts on tab change so the settle animation replays;
           the tabpanel identity (id/aria) stays on the stable outer div -->
      <div
        :id="`asset-panel-${activeTab}`"
        role="tabpanel"
        tabindex="0"
        :aria-labelledby="`asset-tab-${activeTab}`"
      >
        <div :key="activeTab" class="tab-body">
          <TabLive v-if="activeTab === 'live'" :asset-id="assetId" :refresh-tick="runRefreshTick" />
          <TabHistory v-else-if="activeTab === 'history'" :asset-id="assetId" />
          <TabReports v-else-if="activeTab === 'reports'" :asset-id="assetId" />
          <TabKnowledge v-else-if="activeTab === 'knowledge'" :asset-id="assetId" />
          <TabSettings v-else-if="activeTab === 'settings'" :asset-id="assetId" />
        </div>
      </div>
    </template>

    <!-- ─── unknown / not-yet-resolved asset ─────────────────────────────────── -->
    <ObsPanel v-else :title="$t('asset.info')">
      <EmptyState
        :label="rt.ready ? $t('asset.notFound') : $t('asset.loading')"
        :hint="rt.ready ? $t('asset.notFoundHint') : $t('asset.loadingHint')"
      />
      <div v-if="rt.ready" class="unknown-actions">
        <button type="button" class="btn" @click="router.push({ name: 'overview' })">{{ $t('asset.backToOverview') }}</button>
      </div>
    </ObsPanel>
  </div>
</template>

<style scoped>
.ad { display: flex; flex-direction: column; gap: 12px; padding-bottom: 24px; }

/* ── breadcrumb + switcher ── */
.crumb { display: flex; align-items: center; justify-content: space-between; gap: 8px;
  font-size: var(--fs-body); }
.crumb-trail { display: flex; align-items: center; gap: 8px; min-width: 0; }
.crumb-link { background: none; border: 0; padding: 5px 0; color: var(--tx-dim);
  cursor: pointer; font-size: var(--fs-body); letter-spacing: .04em; transition: var(--motion); }
.crumb-link:hover { color: var(--cyan); }
.crumb-sep { color: var(--tx-dim); opacity: .8; }
.crumb-cur { color: var(--tx); letter-spacing: .06em; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; }

/* ── asset switcher (◀ selector ▶) ── */
.crumb-switch { display: flex; align-items: center; gap: 4px; flex-shrink: 0; }
.asw-btn {
  display: inline-flex; align-items: center; justify-content: center;
  width: 34px; height: 34px; border: 1px solid var(--line-2);
  background: var(--bg2); color: var(--tx); border-radius: var(--r-pill);
  cursor: pointer; padding: 0; transition: var(--motion);
}
.asw-btn:hover:not(:disabled) { background: var(--bg3); border-color: var(--cyan-dim); color: var(--tx-hi); }
.asw-btn:active:not(:disabled) { transform: scale(0.96); }
.asw-btn:disabled { opacity: .4; cursor: default; }
.asw-sel {
  display: inline-flex; align-items: center; gap: 7px;
  border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx-hi);
  font-size: var(--fs-body); padding: 4px 12px; border-radius: var(--r-pill); cursor: pointer;
  min-height: 34px; min-width: 0; max-width: 180px; transition: var(--motion);
}
.asw-sel:hover { border-color: var(--cyan-dim); }
.asw-sel:active { transform: scale(0.98); }
.asw-sel:focus-visible { outline: 2px solid var(--cyan-dim); outline-offset: 1px; }
.asw-dot { width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0;
  box-shadow: 0 0 4px currentColor; }
/* the popper CONTAINER (.asw-pop) AND its slot children live in the global
   block at the bottom of this file — see the comment there. Reka renders
   these elements through its own components (SelectViewport etc.), so scoped
   data-v attrs are not guaranteed on any of them. */

/* ── header ── */
.head {
  display: flex; align-items: flex-start; justify-content: space-between;
  gap: 16px; flex-wrap: wrap;
  border: 1px solid var(--line); border-radius: var(--r-lg);
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.02), rgba(255, 255, 255, 0)),
    var(--bg1);
  padding: 16px 18px; box-shadow: var(--shadow-md), var(--panel-hi);
}
.head-main { display: flex; flex-direction: column; gap: 7px; min-width: 0; }
.head-name-row { display: flex; align-items: center; gap: 9px; }
.head-name { margin: 0; font-size: 20px; font-weight: 600; letter-spacing: .01em;
  color: var(--tx-hi); overflow-wrap: anywhere; }
.head-kind { border: 1px solid var(--line-soft); border-radius: var(--r-pill); padding: 2px 10px;
  letter-spacing: .12em; }

.head-verdict { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.vf-word { font-size: var(--fs-emphasis); font-weight: 700; letter-spacing: .14em; }
.vf-tip { margin-left: 2px; }
.vf-sep { color: var(--tx-dim); margin: 0 2px; }
.vf-trust { font-size: var(--fs-body); letter-spacing: .06em; }
.head-reason { font-size: var(--fs-body); color: var(--tx); max-width: 75ch; }

/* gate-fact row — all mono, cyan values (facts are cyan, spec §0) */
.facts { display: flex; align-items: center; gap: 14px; margin-top: 2px; flex-wrap: wrap; }
.fact { display: inline-flex; align-items: baseline; gap: 6px; }
.fact-k { font-size: var(--fs-meta); color: var(--tx-dim); letter-spacing: .04em; }
.fact-v { font-size: 12px; color: var(--cyan); font-variant-numeric: tabular-nums; }
.fact-stale { color: var(--warn); }
.fact-sep { width: 3px; height: 3px; border-radius: 50%; background: var(--line-2); }

.head-actions { display: flex; gap: 8px; align-items: center; }

.btn {
  display: inline-flex; align-items: center; gap: 7px;
  border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: 12px; padding: 7px 16px; border-radius: var(--r-pill); cursor: pointer;
  letter-spacing: .04em; min-height: 32px; white-space: nowrap; transition: var(--motion);
}
.btn:hover:not(:disabled) { background: var(--bg3); border-color: var(--cyan-dim); color: var(--tx-hi); }
.btn:active:not(:disabled) { transform: scale(0.96); }
.btn:disabled { opacity: .6; cursor: default; transform: none; }
.btn-ai { color: var(--violet); }
.btn-ai:hover:not(:disabled) { border-color: var(--violet); background: var(--violet-bg); color: var(--violet); }
.spin { animation: ad-spin 1s linear infinite; }
@keyframes ad-spin { to { transform: rotate(360deg); } }

/* ── segmented tab control (Apple-style) ── */
.tabs {
  display: inline-flex; align-items: center; gap: 2px;
  padding: 3px; border-radius: var(--r-pill);
  background: var(--bg2); border: 1px solid var(--line);
  box-shadow: inset 0 1px 2px rgba(2, 6, 12, 0.4);
}
.tab {
  position: relative; display: inline-flex; align-items: center; gap: 7px;
  background: transparent; border: 0; border-radius: var(--r-pill);
  color: var(--tx); font-size: var(--fs-emphasis); letter-spacing: .03em;
  padding: 7px 16px; cursor: pointer; min-height: 34px;
  transition: var(--motion);
}
.tab:hover { color: var(--tx-hi); }
.tab-on { background: var(--cyan-dim); color: var(--cyan);
  box-shadow: inset 0 0 0 1px var(--cyan-dim), 0 1px 4px rgba(2, 6, 12, 0.3); }
.tab-badge { font-size: var(--fs-meta); font-weight: 700; color: var(--cyan);
  border: 1px solid var(--cyan-dim); border-radius: var(--r-pill); padding: 0 7px;
  background: rgba(70, 226, 219, 0.08); line-height: 1.6; }

.tab-body { min-width: 0; margin-top: 12px;
  animation: tab-in var(--dur-2) var(--ease-out); }
@keyframes tab-in { from { opacity: 0; transform: translateY(4px); }
  to { opacity: 1; transform: none; } }

.unknown-actions { display: flex; justify-content: center; padding-bottom: 16px; }

/* breakpoint: phone→single-column grid (project-wide 699.98px) */
@media (max-width: 699.98px) {
  .head-actions { width: 100%; flex-wrap: wrap; }
  .head-actions .btn { flex: 1; justify-content: center; min-height: 40px; }
  /* segmented pill scrolls when the labels overflow */
  .tabs { overflow-x: auto; scrollbar-width: none; width: 100%; }
  .tabs::-webkit-scrollbar { display: none; }
  .tab { flex: 1 0 auto; justify-content: center; padding: 9px 14px; }
  .crumb { flex-wrap: wrap; row-gap: 6px; }
  .crumb-trail { max-width: 100%; }
  .crumb-switch { margin-left: auto; }
  .asw-sel { max-width: min(220px, calc(100vw - 140px)); }
}
</style>

<style>
/* ── popper popup: GLOBAL block, scoped cannot reach it ──────────────────
   reka teleports SelectContent to <body>, OUTSIDE this component's template,
   and renders the container plus SelectViewport through its own components —
   Vue scoped styles compile to `.asw-pop[data-v-xxx]` and those elements
   carry no data-v attribute, so scoped rules NEVER matched (the popup
   rendered unstyled = transparent). Same pattern as InfoTip's global
   .it-tip block. Every class below is applied to teleported reka content. */
.asw-pop {
  border: 1px solid var(--line-2);
  background: var(--bg1);
  border-radius: var(--r-m);
  z-index: 70;
  box-shadow: var(--shadow-lg);
  overflow: hidden;
  /* opacity-only entrance: reka positions poppers via an inline transform —
     a CSS transform animation would override it and make the popup jump */
  animation: asw-pop-in var(--dur-1) var(--ease-out);
}
@keyframes asw-pop-in { from { opacity: 0; } to { opacity: 1; } }
.asw-filter { position: relative; display: flex; align-items: center;
  border-bottom: 1px solid var(--line); }
.asw-filter-input { flex: 1; background: none; border: 0; color: var(--tx-hi);
  font-size: var(--fs-body); font-family: inherit; padding: 9px 28px 9px 12px;
  min-height: 36px; }
.asw-filter-input:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: -2px; }
.asw-filter-input::placeholder { color: var(--tx-dim); }
.asw-filter-input::-webkit-search-cancel-button { display: none; }
.asw-filter-clear { position: absolute; right: 4px; font-size: var(--fs-emphasis);
  color: var(--tx-dim); cursor: pointer; padding: 4px 8px; min-width: 30px; min-height: 30px;
  border: 0; border-radius: var(--r-pill); background: none; }
.asw-filter-clear:hover { color: var(--tx-hi); background: var(--bg2); }
.asw-viewport { max-height: 300px; overflow-y: auto; overscroll-behavior: contain; }
.asw-item { display: flex; align-items: center; gap: 8px; padding: 9px 12px;
  font-size: var(--fs-body); color: var(--tx); cursor: pointer; }
.asw-item[data-highlighted] { background: var(--bg2); color: var(--cyan); }
.asw-check { margin-left: auto; color: var(--cyan); font-size: var(--fs-body); }
.asw-no-match { padding: 14px 12px; font-size: var(--fs-body); color: var(--tx-dim);
  text-align: center; }
</style>

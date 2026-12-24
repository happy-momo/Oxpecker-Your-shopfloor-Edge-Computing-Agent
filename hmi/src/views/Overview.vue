<script setup lang="ts">
// Overview `/` (spec §5.1): the observation-deck home page.
//   设备总览 heading + LIVE indicator
//   signature① FleetSpectrum strip (primary navigation, no card wall)
//   ACTIVE VERDICTS panel — only assets needing a human:
//     state ∈ {critical, offline, stale} || overall_level ∈ {warn, crit}
//     || unacked alerts. warn/crit rows expand (reticle verdict word +
//     sparkline + slope annotation + trust + 查详情/问 AI); fault-type assets
//     (offline/stale) render as a compact row with 确认告警.
//   全场台账 panel — one hairline row per asset (ID/name + mono metric values
//     + coverage bar + state dot), row click → /asset/{id}.
//
// Data: runtime store only — loadOverview/history filled it, SSE mutations
// keep segments, rows and numbers moving without any local polling here.
import { computed, inject, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useRuntime, type AssetCard } from '../stores/runtime'
import { stateMeta, levelMeta, stateLabel, levelLabel, type AssetState, type AlertLevel } from '../theme/meta'
import { localizeConditionText } from '../copy'
import { toast } from '../stores/toast'
import ObsPanel from '../components/ObsPanel.vue'
import FleetSpectrum from '../components/FleetSpectrum.vue'
import VerdictFrame from '../components/VerdictFrame.vue'
import StateDot from '../components/StateDot.vue'
import TrustBar from '../components/TrustBar.vue'
import CoverageBar from '../components/CoverageBar.vue'
import EmptyState from '../components/EmptyState.vue'
import ConnStatus from '../components/ConnStatus.vue'
import Sparkline from '../components/Sparkline.vue'
import InfoTip from '../components/InfoTip.vue'
import { i18n } from '../i18n'
import { apiMsg } from '../i18n/apiMsg'

const rt = useRuntime()
const router = useRouter()
const openQa = inject<(assetId?: string) => void>('openQa', () => {})

// ------------------------------------------------------------- conn display --
// same truth-telling rule as the App shell: an open stream whose last event is
// older than the freshness gate reads RECONNECTING (rt.nowSec keeps it ticking).
// ConnStatus has no 'offline' member — map it onto reconnecting (same gray).
const connDisplay = computed<'online' | 'reconnecting' | 'connecting'>(() => {
  if (rt.conn !== 'online') return rt.conn === 'offline' ? 'reconnecting' : rt.conn
  const staleMs = rt.nowSec * 1000 + 500 - rt.lastEventAt
  return staleMs > 60_000 ? 'reconnecting' : 'online'
})

// -------------------------------------------------------------- state utils --
function stateOf(c: AssetCard): AssetState {
  const s = (c.runtime.state || '') as AssetState
  return stateMeta[s] ? s : 'unknown'
}

/** backend overall_level ∈ info|warn|critical (+unknown when gated) → AlertLevel */
function levelOf(c: AssetCard): AlertLevel {
  const lv = c.runtime.overall_level || ''
  return lv === 'warn' || lv === 'critical' || lv === 'crit'
    ? (lv === 'critical' ? 'crit' : 'warn')
    : 'ok'
}

/** TRUE when EVERY configured metric has an empty alarm band (warn/crit all
 *  null): the asset is collected but has no judging criteria yet. An INFO
 *  verdict on such an asset is "no criteria", NOT "verified normal" — the
 *  ledger note + dot color must say so or the fleet reads as all-green. */
function isCollectOnly(c: AssetCard): boolean {
  const cfg = c.config?.metrics || c.metrics || []
  if (!cfg.length) return false
  return cfg.every((m) =>
    (m.warn_min ?? null) === null && (m.warn_max ?? null) === null
    && (m.crit_min ?? null) === null && (m.crit_max ?? null) === null)
}

/** the read gate blocks interpretation on fault states — never fake a trend */
function isFaultState(c: AssetCard): boolean {
  const st = stateOf(c)
  return st === 'offline' || st === 'stale'
}

const unackedOf = (id: string) => rt.alertCountFor(id)

// ------------------------------------------------------------- verdict rows --
// warn/crit assets get the expanded verdict row; offline/stale (with no alarm
// level of their own) get the compact fault row. Everything else — healthy,
// planned downtime, insufficient, unknown — never needs a human here.
const verdictAssets = computed(() =>
  rt.overviewCards.filter((c) => {
    const st = stateOf(c)
    if (st === 'critical' || st === 'offline' || st === 'stale') return true
    const lv = c.runtime.overall_level || ''
    if (lv === 'warn' || lv === 'critical' || lv === 'crit') return true
    return unackedOf(c.asset_id) > 0
  }))

const expandedAssets = computed(() =>
  verdictAssets.value.filter((c) => levelOf(c) !== 'ok'))

/** offline/stale rows whose verdict is already shown by an expanded row */
const compactFaults = computed(() => {
  const ids = new Set(expandedAssets.value.map((c) => c.asset_id))
  return verdictAssets.value.filter((c) => isFaultState(c) && !ids.has(c.asset_id))
})

// ------------------------------------------------------------ trend & slope --
// WHAT THE SERIES ACTUALLY IS: `/api/overview` runtime.series is built by the
// backend `_sparkline_series` from the asset's FIRST configured metric (same
// for the telemetry SSE path, which appends data.metrics[0]), and the point
// carries no metric key. So the trend thumbnail's label/slope/unit must
// describe that first metric — never the worst-band one, or pump1 would read
// "↘ 0.1mm/s" over a temperature line. Worst-band identity stays where it
// belongs: the verdict state word + ledger values.
/** the card's first configured metric key = the plotted series' actual key
 * (mirrors backend `next(m.key for m in metrics if m)`) */
function firstKeyOf(c: AssetCard): string {
  const cfg = c.config?.metrics || c.metrics || []
  for (const m of cfg) { if (m && m.key) return m.key }
  return ''
}

function unitOf(c: AssetCard, key: string): string {
  const spec = (c.config?.metrics || c.metrics || []).find((m) => m.key === key)
  return spec?.unit || ''
}

interface Trend { pts: number[]; slope: number }

/** sparkline of the FIRST metric's history, oldest → newest (spec: history=8) */
function trendOf(c: AssetCard): Trend {
  const pts = (c.runtime.series || [])
    .map((p) => p.value)
    .filter((v): v is number => v !== null)
  if (!firstKeyOf(c) || pts.length < 2) return { pts: [], slope: 0 }
  return { pts, slope: pts[pts.length - 1] - pts[pts.length - 2] }
}

function slopeText(t: Trend, unit: string): string {
  if (!t.pts.length) return ''
  // arrow direction uses the ROUNDED delta (a -0.04 jitter is not a trend),
  // but the magnitude prints the RAW |delta| so a -0.04 drift reads "↘ 0.0"
  // instead of a bare arrow with no number
  const r = Math.round(t.slope * 10) / 10
  const arrow = r > 0 ? '↗' : r < 0 ? '↘' : '→'
  return `${arrow} ${i18n.global.t('common.perWindow', { v: `${Math.abs(t.slope).toFixed(1)}${unit}` })}`
}

/** rising series on a warn verdict gets the warm tone (visual "↗" cue) */
function slopeColor(t: Trend): string {
  return Math.round(t.slope * 10) / 10 > 0 ? 'var(--warn)' : 'var(--tx-dim)'
}

// ------------------------------------------------------------------- trust --
// Backend trust is a vocabulary (full|partial|low|none), the bar needs a
// number. Presentation mapping (client-side): full→100 / partial→60 /
// low→30 / none→0; the level prop drives the color so the bar never looks
// healthier than the verdict it came from.
const TRUST_PCT: Record<string, number> = { full: 100, partial: 60, low: 30, none: 0 }
const TRUST_LEVEL: Record<string, 'high' | 'medium' | 'low'> = {
  full: 'high', partial: 'medium', low: 'low', none: 'low',
}
function trustPct(c: AssetCard): number {
  return TRUST_PCT[c.runtime.trust || 'none'] ?? 0
}
function trustLevelOf(c: AssetCard): 'high' | 'medium' | 'low' {
  return TRUST_LEVEL[c.runtime.trust || 'none'] ?? 'low'
}

// -------------------------------------------------------------- ledger rows --
// many-metric assets (scan-configured, 20+) would wrap a full key+value+unit
// cell per metric into a multi-line row and turn the ledger into noise. The
// summary keeps the row ONE line: worst-ranked cells first (excursions always
// visible), the rest folded into a +N badge whose title carries every key.
const LEDGER_CELL_LIMIT = 3

/** worst-first ranking: critical > warn > info/unknown, ties keep config order */
const LEVEL_RANK: Record<string, number> = { critical: 0, crit: 0, warn: 1 }

interface LedgerCell { k: string; v: string; unit: string; level: string }

function ledgerCells(c: AssetCard): LedgerCell[] {
  const cfg = c.config?.metrics || c.metrics || []
  const vals = c.runtime.latest_values || {}
  const levels = c.runtime.latest_levels || {}
  let cells: LedgerCell[]
  if (cfg.length) {
    cells = cfg.map((m) => ({
      k: m.key,
      v: fmtVal(vals[m.key]),
      unit: m.unit || '',
      level: levels[m.key] || 'info',
    }))
  } else {
    cells = Object.keys(vals).map((k) => ({ k, v: fmtVal(vals[k]), unit: '', level: levels[k] || 'info' }))
  }
  return cells
    .map((cell, i) => ({ ...cell, i }))
    .sort((a, b) => (LEVEL_RANK[a.level] ?? 2) - (LEVEL_RANK[b.level] ?? 2) || a.i - b.i)
    .map(({ i, ...cell }) => cell)
}

function ledgerShown(c: AssetCard): LedgerCell[] {
  return ledgerCells(c).slice(0, LEDGER_CELL_LIMIT)
}

/** all keys beyond the shown three — the +N badge's hover list */
function ledgerHiddenKeys(c: AssetCard): string[] {
  return ledgerCells(c).slice(LEDGER_CELL_LIMIT).map((cell) => cell.k)
}

function ledgerLevelColor(level: string): string {
  if (level === 'critical' || level === 'crit') return 'var(--crit)'
  if (level === 'warn') return 'var(--warn)'
  return 'var(--tx-hi)'
}

function fmtVal(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—'
  return Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(1)
}

/** fault/gated assets show the gate fact instead of metric numbers (spec 5.1) */
function ledgerNote(c: AssetCard): string {
  const st = stateOf(c)
  if (st === 'planned_downtime') return i18n.global.t('overview.ledger.planned')
  if (st === 'stale') return i18n.global.t('overview.ledger.stale')
  if (st === 'offline') return i18n.global.t('overview.ledger.offline')
  if (st === 'insufficient') return i18n.global.t('overview.ledger.insufficient')
  if (st === 'partial') return i18n.global.t('overview.ledger.partial')
  if (st === 'unknown') return i18n.global.t('overview.ledger.unknown')
  // healthy-but-uncalibrated: an INFO verdict with no alarm bands anywhere is
  // "collecting, no criteria yet" — never render it as a green "normal"
  if (stateOf(c) === 'healthy' && isCollectOnly(c)) {
    return i18n.global.t('overview.ledger.collectOnly')
  }
  return ''
}

// ------------------------------------------------------------------ actions --
function openAsset(id: string) { router.push({ path: `/asset/${id}` }) }

function askAi(id: string) { openQa(id) }

const acking = ref<Record<string, boolean>>({})

/** 确认告警 — ack the asset's newest unacked alert via the store action
 * (which POSTs and updates the local record in one step). */
async function ackAsset(c: AssetCard) {
  const a = rt.alerts.find((x) => x.asset_id === c.asset_id && !x.acked)
  if (!a) return
  acking.value[c.asset_id] = true
  try {
    await rt.acknowledge(c.asset_id, a.ts)
    toast(i18n.global.t('overview.ackOk', { name: c.name }))
  } catch (e) {
    toast(i18n.global.t('errors.ackFailed', { msg: apiMsg(e) }), 'crit')
  } finally {
    acking.value[c.asset_id] = false
  }
}

// ------------------------------------------------------------------- mount --
onMounted(() => {
  // history=8 sparks the verdict trend thumbnails; App.vue pre-loads it too,
  // this covers a cold deep-link straight to `/`
  // A mid-session 401 rejects here too — the shell's re-PIN flow owns the
  // recovery (same swallow-and-resync pattern as App.vue's own preload).
  if (!rt.overviewCards[0]?.runtime?.series) {
    rt.loadOverview(true).catch(() => { /* re-auth / streams resync */ })
  }
})
</script>

<template>
  <div class="page">
    <!-- ─── header ─────────────────────────────────────────────────────────── -->
    <header class="head">
      <div>
        <span class="eyebrow">{{ $t("overview.eyebrow") }}</span>
        <h1 class="title">{{ $t("navTitles.overview") }}</h1>
      </div>
      <ConnStatus :conn="connDisplay" :last-event-at="rt.lastEventAt" />
    </header>

    <!-- ─── signature① 舰队光谱带 ───────────────────────────────────────────── -->
    <div v-if="rt.overviewCards.length" class="spectrum-block">
      <div class="spec-meta">
        <span class="eyebrow">{{ $t("overview.spectrumHint") }}</span>
        <span class="eyebrow mono">{{ $t("overview.assetCount", { n: rt.overviewCards.length }) }}</span>
      </div>
      <FleetSpectrum :cards="rt.overviewCards" @select="openAsset" />
    </div>

    <template v-if="rt.overviewCards.length">
      <!-- ─── ACTIVE VERDICTS ────────────────────────────────────────────────── -->
      <ObsPanel :title="$t('overview.needsAttention')" :meta="`${verdictAssets.length} ${$t('overview.items')}`">
        <EmptyState
          v-if="!verdictAssets.length"
          :label="$t('overview.allNominal')"
          :hint="$t('overview.allNominalHint')"
        />
        <template v-else>
          <!-- expanded rows: warn / crit -->
          <div v-for="c in expandedAssets" :key="c.asset_id" class="vrow">
            <div class="vrow-main">
              <VerdictFrame :color="levelMeta[levelOf(c)].color">
                <span class="vf-word" :style="{ color: levelMeta[levelOf(c)].color }">
                  {{ levelLabel(levelOf(c)) }}
                </span>
              </VerdictFrame>
              <button
                type="button"
                class="vrow-ident vrow-ident-btn"
                :aria-label="$t('overview.openDetail') + ': ' + c.name"
                @click="openAsset(c.asset_id)"
              >
                <span class="vrow-name">{{ c.name }}</span>
                <span class="vrow-id mono">{{ c.asset_id }}</span>
              </button>
              <div class="vrow-spark">
                <Sparkline
                  v-if="trendOf(c).pts.length >= 2"
                  :points="trendOf(c).pts"
                  :color="levelMeta[levelOf(c)].color"
                />
                <span
                  class="vrow-slope mono"
                  :style="{ color: slopeColor(trendOf(c)) }"
                >{{ slopeText(trendOf(c), unitOf(c, firstKeyOf(c))) }}</span>
              </div>
              <div class="vrow-trust">
                <span class="vrow-trust-label">
                  <span class="eyebrow">{{ $t("qa.trust") }}</span>
                  <InfoTip term="trust" class="vrow-tip" />
                </span>
                <TrustBar :trust="trustPct(c)" :level="trustLevelOf(c)" />
              </div>
              <div class="vrow-actions">
                <button type="button" class="act" @click.stop="openAsset(c.asset_id)">{{ $t("overview.openDetail") }}</button>
                <button type="button" class="act act-ai" @click.stop="askAi(c.asset_id)">{{ $t("overview.askAi") }}</button>
              </div>
              <span
                v-if="unackedOf(c.asset_id) > 0"
                class="vrow-badge mono"
                :style="{ color: levelMeta[levelOf(c)].color }"
                :title="$t('alerts.unackedCount', { n: unackedOf(c.asset_id) })"
              >{{ unackedOf(c.asset_id) }}</span>
            </div>
            <div class="vrow-headline">{{ localizeConditionText(c.runtime.headline || c.runtime.state_reason) }}</div>
          </div>

          <!-- compact fault rows: offline / stale (gated — no trend to show) -->
          <template v-if="compactFaults.length">
            <div class="hline" />
            <div
              v-for="c in compactFaults"
              :key="`f-${c.asset_id}`"
              class="frow"
            >
              <StateDot :state="stateOf(c)" :glow="stateOf(c) === 'offline'" />
              <button
                type="button"
                class="frow-ident"
                :aria-label="$t('overview.openDetail') + ': ' + c.name"
                @click="openAsset(c.asset_id)"
              >
                <span class="frow-name" :title="c.name">{{ c.name }}</span>
                <span class="frow-id mono" :title="c.asset_id">{{ c.asset_id }}</span>
              </button>
              <span class="frow-reason">{{ localizeConditionText(c.runtime.state_reason) || stateLabel(stateOf(c)) }}</span>
              <span
                v-if="unackedOf(c.asset_id) > 0"
                class="frow-badge mono"
                :style="{ color: stateMeta[stateOf(c)].color }"
                :title="$t('alerts.unackedCount', { n: unackedOf(c.asset_id) })"
              >{{ unackedOf(c.asset_id) }}</span>
              <button
                v-if="unackedOf(c.asset_id) > 0"
                type="button"
                class="act"
                :disabled="!!acking[c.asset_id]"
                @click.stop="ackAsset(c)"
              >{{ acking[c.asset_id] ? $t('overview.acking') : $t('overview.ackAlert') }}</button>
            </div>
          </template>
        </template>
      </ObsPanel>

      <!-- ─── 全场台账 ───────────────────────────────────────────────────────── -->
      <ObsPanel :title="$t('overview.allAssets')" :meta="`${rt.overviewCards.length} ${$t('overview.units')}`">
        <div
          v-for="c in rt.overviewCards"
          :key="c.asset_id"
          class="lrow"
          :class="{ 'lrow-has-alerts': unackedOf(c.asset_id) > 0 }"
          :aria-label="$t('alerts.openDetailHint') + ': ' + c.name"
          role="button"
          tabindex="0"
          @click="openAsset(c.asset_id)"
          @keydown.enter.prevent="openAsset(c.asset_id)"
          @keydown.space.prevent="openAsset(c.asset_id)"
        >
          <span class="lrow-id mono" :title="c.asset_id">{{ c.asset_id }}</span>
          <span class="lrow-name" :title="c.name">{{ c.name }}</span>
          <span v-if="ledgerNote(c)" class="lrow-note"
            :title="stateOf(c) === 'healthy' && isCollectOnly(c)
              ? $t('overview.collectOnlyTip')
              : localizeConditionText(c.runtime.state_reason) || ledgerNote(c)"
          >{{ ledgerNote(c) }}</span>
          <span v-else class="lrow-vals mono">
            <span
              v-for="cell in ledgerShown(c)"
              :key="cell.k"
              class="lrow-val"
              :title="cell.k"
            >
              <span class="lrow-key">{{ cell.k }}</span>
              <span :style="{ color: ledgerLevelColor(cell.level) }">{{ cell.v }}</span>
              <span class="lrow-unit">{{ cell.unit }}</span>
            </span>
            <span
              v-if="ledgerHiddenKeys(c).length"
              class="lrow-more mono"
              :title="ledgerHiddenKeys(c).join('、')"
            >+{{ ledgerHiddenKeys(c).length }}</span>
          </span>
          <span class="lrow-cov"><CoverageBar :coverage="c.runtime.coverage" :samples="c.runtime.sample_count" /></span>
          <span class="lrow-dot"
            :title="stateOf(c) === 'healthy' && isCollectOnly(c)
              ? $t('overview.collectOnlyTip')
              : stateLabel(stateOf(c))"
          >
            <StateDot :state="stateOf(c) === 'healthy' && isCollectOnly(c) ? 'unknown' : stateOf(c)"
              :glow="stateOf(c) === 'critical' || stateOf(c) === 'offline'" />
          </span>
          <span
            v-if="unackedOf(c.asset_id) > 0"
            class="lrow-alert mono"
            :title="$t('alerts.unackedCount', { n: unackedOf(c.asset_id) })"
          >{{ unackedOf(c.asset_id) }}</span>
        </div>
      </ObsPanel>
    </template>

    <ObsPanel v-else-if="rt.ready" :title="$t('overview.ledgerTitle')">
      <EmptyState :label="$t('overview.noAssets')" :hint="$t('overview.noAssetsHint')" />
    </ObsPanel>
  </div>
</template>

<style scoped>
.page { display: flex; flex-direction: column; gap: 14px; padding-bottom: 24px; }

/* every ObsPanel body on the overview gets breathing room + grouped-row rhythm */
.page :deep(.op-body) { display: flex; flex-direction: column; gap: 6px; padding: 10px; }

/* ── header ── */
.head { display: flex; align-items: flex-end; justify-content: space-between; gap: 12px; }
.title { margin: 2px 0 0; font-size: 20px; font-weight: 600; letter-spacing: .01em; }

/* ── spectrum ── */
.spectrum-block { display: flex; flex-direction: column; gap: 6px; }
.spec-meta { display: flex; justify-content: space-between; align-items: center; }

/* ── verdict rows (expanded) ── */
.vrow { position: relative; padding: 12px 14px 10px; border-radius: var(--r-m);
  background: var(--bg2); border: 1px solid transparent;
  box-shadow: var(--shadow-xs); transition: var(--motion); }
/* last vrow when NO fault rows follow (the .hline/.frow then own the divider) */
.vrow:last-of-type:not(:last-child) { border-bottom: 0; }
.vrow:hover { box-shadow: var(--shadow-sm);
  border-color: var(--line-soft); }
.vrow:active { transform: scale(0.99); }
.vrow-main {
  position: relative;
  display: grid;
  grid-template-columns: auto minmax(140px, 1.1fr) minmax(150px, 1.4fr) auto auto auto;
  gap: 14px;
  align-items: center;
}
.vrow-verdict { display: flex; align-items: center; }
.vf-word { font-size: var(--fs-emphasis); font-weight: 700; letter-spacing: .14em; }
.vrow-ident { display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.vrow-ident-btn { appearance: none; padding: 4px; margin: -4px; border: 0;
  background: none; text-align: left; cursor: pointer; border-radius: var(--r-s); }
.vrow-ident-btn:hover .vrow-name { color: var(--cyan); }
.vrow-name { font-size: var(--fs-emphasis); font-weight: 600; color: var(--tx-hi);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.vrow-id { font-size: var(--fs-meta); color: var(--tx-dim); letter-spacing: .06em;
  overflow: hidden; text-overflow: ellipsis; }
.vrow-spark { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.vrow-spark :deep(.spark) { height: 24px; }
.vrow-slope { font-size: var(--fs-meta); color: var(--tx); }
.vrow-trust { display: flex; flex-direction: column; gap: 3px; align-items: flex-start; }
.vrow-trust-label { display: inline-flex; align-items: center; gap: 4px; }
.vrow-tip { margin-left: 0; }
.vrow-actions { display: flex; gap: 6px; }

.act {
  border: 1px solid var(--line-2); background: var(--bg2); color: var(--tx);
  font-size: var(--fs-body); padding: 5px 12px; border-radius: var(--r-pill); cursor: pointer;
  letter-spacing: .04em; white-space: nowrap;
  min-height: 34px; transition: var(--motion);
}
.act:hover { background: var(--bg3); border-color: var(--cyan); color: var(--tx-hi); }
.act:active { transform: scale(0.96); }
.act:disabled { opacity: .55; cursor: default; transform: none; }
.act-ai { color: var(--violet); }
.act-ai:hover { border-color: var(--violet); background: var(--violet-bg); }

.vrow-badge, .frow-badge {
  font-size: var(--fs-body); font-weight: 700;
  border: 1px solid var(--line-2); border-radius: 999px;
  padding: 1px 7px; background: var(--bg2);
}
/* badge sits as its own grid column AFTER the actions — never absolute,
   or it lands on top of 问 AI when a row has unacked alerts */
.vrow-badge { text-align: center; }
.vrow-headline { margin-top: 8px; font-size: var(--fs-body); color: var(--tx); }

/* ── fault rows (compact) ── */
.frow {
  display: grid;
  grid-template-columns: auto minmax(100px, 1fr) minmax(100px, 2fr) auto auto;
  align-items: center; gap: 10px;
  padding: 10px 14px;
  border-radius: var(--r-m);
  transition: var(--motion);
}
.frow:hover { background: var(--bg2);
  box-shadow: var(--shadow-sm); }
.frow:active { transform: scale(0.99); }
.frow-ident { display: flex; align-items: baseline; gap: 10px; min-width: 0;
  padding: 4px; margin: -4px; border: 0; border-radius: var(--r-m);
  background: none; text-align: left; cursor: pointer; }
.frow-ident:hover .frow-name { color: var(--cyan); }
.frow-name { font-size: var(--fs-emphasis); font-weight: 600; color: var(--tx-hi);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.frow-id { font-size: var(--fs-meta); color: var(--tx-dim); letter-spacing: .06em;
  overflow: hidden; text-overflow: ellipsis; }
.frow-reason { min-width: 0; font-size: var(--fs-body); color: var(--tx);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* ── ledger rows ── */
.lrow {
  display: grid;
  grid-template-columns: minmax(72px, 100px) minmax(110px, 170px) minmax(120px, 1fr) auto auto auto;
  gap: 12px;
  align-items: center;
  min-height: 48px;
  padding: 8px 14px;
  border-radius: var(--r-m);
  cursor: pointer;
  transition: var(--motion);
}
.lrow:last-child { border-bottom: 0; }
.lrow:hover, .lrow:focus-visible { background: var(--bg2);
  box-shadow: var(--shadow-sm); }
.lrow:active { transform: scale(0.99); }
.lrow-id { font-size: var(--fs-meta); color: var(--tx-dim); letter-spacing: .06em;
  min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.lrow-name { font-size: var(--fs-emphasis); color: var(--tx-hi); font-weight: 500;
  min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.lrow-note { min-width: 0; font-size: var(--fs-body); color: var(--tx);
  overflow-wrap: normal; word-break: normal; }
.lrow-vals { display: flex; gap: 16px; flex-wrap: wrap; align-items: baseline; min-width: 0; }
.lrow-val { font-size: var(--fs-body); color: var(--tx-hi); white-space: nowrap; }
.lrow-key { color: var(--tx-dim); font-size: var(--fs-meta); }
.lrow-unit { color: var(--tx-dim); font-size: var(--fs-meta); margin-left: 2px; }
.lrow-more {
  font-size: var(--fs-meta); color: var(--tx-dim); font-weight: 700;
  border: 1px solid var(--line-2); border-radius: 999px;
  padding: 1px 7px; white-space: nowrap; cursor: help; background: var(--bg2);
}
.lrow-cov, .lrow-dot { display: inline-flex; }
.lrow-alert { font-size: var(--fs-body); font-weight: 700; color: var(--crit);
  border: 1px solid var(--line-2); border-radius: 999px; padding: 1px 7px;
  background: var(--bg2); }

/* breakpoint: tablet→stack (project-wide 899.98px; phone grid = 699.98px,
   detail-tab side rail = 1099.98px; do not invent new widths) */
@media (max-width: 899.98px) {
  .vrow-main { grid-template-columns: auto minmax(0, 1fr); }
  .vrow-spark { grid-column: 1 / -1; }
  .vrow-trust { flex-direction: row; align-items: center; gap: 8px; }
  .vrow-actions { grid-column: 1 / -1; flex-wrap: wrap; }
  .frow { grid-template-columns: auto minmax(0, 1fr) auto auto; }
  .frow-ident { flex-direction: column; align-items: flex-start; gap: 2px; }
  .frow-id { display: none; }
  .frow-reason { grid-column: 2 / -1; white-space: normal; }
  .lrow { grid-template-columns: minmax(0, 1fr) auto;
    grid-template-areas: 'identity state' 'name state' 'values values';
    gap: 6px 12px; }
  .lrow-has-alerts { grid-template-columns: minmax(0, 1fr) auto auto;
    grid-template-areas: 'identity coverage state' 'name coverage alerts' 'values values values'; }
  .lrow-id { grid-area: identity; }
  .lrow-name { grid-area: name; }
  .lrow-note { grid-area: values; }
  .lrow-vals { grid-area: values; gap: 8px 14px; }
  .lrow-cov { grid-area: coverage; }
  .lrow-dot { grid-area: state; justify-self: end; }
  .lrow-alert { grid-area: alerts; justify-self: end; }
}

@media (max-width: 699.98px) {
  .lrow-cov :deep(.cb-track) { display: none; }
  .lrow-cov :deep(.cb) { gap: 4px; }
  .vrow-actions .act { flex: 1; min-height: 40px; }
}

</style>

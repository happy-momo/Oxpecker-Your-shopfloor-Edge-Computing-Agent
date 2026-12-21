<script setup lang="ts">
// FleetSpectrum — signature element ① (spec §3.1): one segmented strip
// where each asset is a segment flex-weighted by its snapshot sample count
// (equal when no snapshot), colored by stateMeta, labeled with an uppercase
// truncated asset-id short-code. crit segments glow + "!"; warn with a positive
// slope gets "↗". Hover lightens to --bg3 with a Reka tooltip (状态/覆盖/最新值);
// click → /asset/{id}. This is the overview's primary navigation — no card wall.
//
// Data contract: cards = runtime.overviewCards. The strip re-colors live from
// the store's SSE-driven card mutations (no local copy of the data).
import { TooltipContent, TooltipPortal, TooltipProvider, TooltipRoot, TooltipTrigger } from 'reka-ui'
import { stateMeta, stateLabel, type AssetState } from '../theme/meta'
import { i18n } from '../i18n'
import type { AssetCard } from '../stores/runtime'

const props = defineProps<{ cards: AssetCard[] }>()
const emit = defineEmits<{ (e: 'select', assetId: string): void }>()

const NORM = 180  // a full 60s @ 1Hz window; weights cap here so a single
                  // healthy asset cannot flatten the others to slivers

function stateOf(card: AssetCard): AssetState {
  const s = (card.runtime.state || '') as AssetState
  return stateMeta[s] ? s : 'unknown'
}

/** dark-bg states (unknown family): label flips to a readable light gray */
function isDimState(st: AssetState): boolean {
  return st === 'planned_downtime' || st === 'insufficient' || st === 'unknown' || st === 'partial'
}

/**
 * crit-grade segments glow: critical itself plus offline (meta.ts treats data
 * faults as crit — same red, so a dead asset must pulse too, not sit still).
 */
function isCritGrade(st: AssetState): boolean {
  return st === 'critical' || st === 'offline'
}

function colorOf(card: AssetCard): string {
  return stateMeta[stateOf(card)].color
}

/** flex-grow weight: sample-count based, equal when nothing has data */
function weightOf(card: AssetCard): number {
  const n = card.runtime.sample_count || 0
  return n > 0 ? Math.min(n / NORM, 1) : 0.12
}

/** short-code: uppercase asset id, truncated to 6 chars per the brief */
function shortCode(id: string): string {
  const u = (id || '').toUpperCase()
  return u.length > 6 ? u.slice(0, 6) : u
}

/** planned downtime / insufficient / unknown carry an explanatory suffix */
function stateSuffix(card: AssetCard): string {
  const st = stateOf(card)
  if (st === 'planned_downtime') return ` · ${i18n.global.t('meta.state.planned_downtime')}`
  if (st === 'insufficient') return ` · ${i18n.global.t('meta.state.insufficient')}`
  if (st === 'unknown') return ` · ${i18n.global.t('meta.state.unknown')}`
  return ''
}

function suffix(card: AssetCard): string {
  const st = stateOf(card)
  if (st === 'critical' || st === 'offline') return ' !'
  if (st === 'warn') return slopeOf(card) > 0 ? ' ↗' : ''
  return ''
}

/**
 * WHAT THE SERIES ACTUALLY IS: runtime.series is the asset's FIRST configured
 * metric (backend `_sparkline_series` / telemetry `metrics[0]`; the point
 * carries no key). So the ↗ may only fire when a first metric exists at all —
 * mirroring the backend's `if not first_key: return []` gate — and with the
 * same rounded-delta rule as the Overview verdict slope, so the strip and the
 * verdict row can never advertise a rise the other one doesn't.
 */
function firstKeyOf(card: AssetCard): string {
  const cfg = card.config?.metrics || card.metrics || []
  for (const m of cfg) { if (m && m.key) return m.key }
  return ''
}

/** rounded positive slope of the first-metric series, oldest → newest */
function slopeOf(card: AssetCard): number {
  if (!firstKeyOf(card)) return 0
  const s = card.runtime.series || []
  if (s.length < 2) return 0
  const a = s[s.length - 2].value
  const b = s[s.length - 1].value
  if (a === null || b === null) return 0
  return Math.round((b - a) * 10) / 10
}

/** tooltip facts: 状态 / 覆盖 / 最新值 (spec §3.1). Scan-configured assets
 *  carry 20+ metrics — a full list turns the tooltip into a wall. Show the
 *  worst three first (same ranking rule as the Overview ledger row) and fold
 *  the rest into one “…等 N 项” line. */
const TIP_METRIC_LIMIT = 3
const LEVEL_RANK: Record<string, number> = { critical: 0, crit: 0, warn: 1 }

function tipLines(card: AssetCard): string[] {
  const st = stateMeta[stateOf(card)]
  const cov = Math.round((card.runtime.coverage || 0) * 100)
  const vals = card.runtime.latest_values || {}
  const levels = card.runtime.latest_levels || {}
  const keys = Object.keys(vals)
  const l: string[] = [
    `${i18n.global.t('common.state')} ${stateLabel(stateOf(card))} · ${i18n.global.t('common.coverage')} ${cov}%`,
  ]
  if (keys.length) {
    const ranked = keys
      .map((k, i) => ({ k, i, rank: LEVEL_RANK[levels[k]] ?? 2 }))
      .sort((a, b) => a.rank - b.rank || a.i - b.i)
    for (const { k } of ranked.slice(0, TIP_METRIC_LIMIT)) {
      l.push(`${k} ${fmtVal(vals[k])}`)
    }
    const rest = ranked.length - TIP_METRIC_LIMIT
    if (rest > 0) l.push(i18n.global.t('common.andMore', { n: ranked.length }))
  } else {
    l.push(i18n.global.t('common.noLatest'))
  }
  return l
}

function fmtVal(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—'
  return Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(1)
}

function onKey(e: KeyboardEvent, id: string) {
  if (e.key === 'Enter' || e.key === ' ') {
    e.preventDefault()
    emit('select', id)
  }
}
</script>

<template>
  <TooltipProvider :delay-duration="200">
    <div
      class="spec-wrap"
      role="group"
      :aria-label="$t('common.spectrumAria')"
    >
      <TooltipRoot v-for="c in props.cards" :key="c.asset_id">
        <TooltipTrigger
          as-child
        >
          <button
            type="button"
            class="seg"
            :class="{ 'seg-crit': isCritGrade(stateOf(c)), 'seg-dim': isDimState(stateOf(c)) }"
            :style="{
              '--seg-c': colorOf(c),
              '--seg-w': String(weightOf(c)),
            }"
            :aria-label="`${c.asset_id} ${stateLabel(stateOf(c))}, ` + $t('alerts.openDetailHint')"
            @click="emit('select', c.asset_id)"
            @keydown="onKey($event, c.asset_id)"
          >
            <span class="seg-label mono">{{ shortCode(c.asset_id) }}{{ suffix(c) }}{{ stateSuffix(c) }}</span>
          </button>
        </TooltipTrigger>
        <TooltipPortal>
          <TooltipContent class="spec-tip" :side-offset="6">
            <span class="spec-tip-name">{{ c.name }}</span>
            <span v-for="(t, i) in tipLines(c)" :key="i" class="spec-tip-line mono">{{ t }}</span>
          </TooltipContent>
        </TooltipPortal>
      </TooltipRoot>
    </div>
  </TooltipProvider>
</template>

<style scoped>
.spec-wrap {
  display: flex;
  /* wrap at fleet scale: 25+ assets would otherwise clip the tail segments
   * (overflow: hidden silently ate them). The strip reflows into rows and
   * keeps every asset reachable — the spectrum idea survives, just taller. */
  flex-wrap: wrap;
  gap: 3px;
  border: 1px solid var(--line);
  border-radius: var(--r-pill);
  overflow: hidden;
  background: var(--bg1);
  padding: 3px;
  box-shadow: var(--shadow-sm), var(--panel-hi);
}

.seg {
  position: relative;
  flex: 1 1 0;
  flex-grow: var(--seg-w, 0.12);
  min-width: 28px;
  height: 26px;
  border: 0;
  padding: 0;
  margin: 0;
  background: var(--seg-c);
  color: var(--bg0);
  cursor: pointer;
  text-align: left;
  border-radius: var(--r-pill);
  transition: filter .15s var(--ease-out), transform .15s var(--ease-out),
    background-color .15s var(--ease-out), flex-grow .5s var(--ease-out);
}

/* hover 抬亮至 --bg3（spec §3.1）— tint eases with the lift now */
.seg:hover, .seg:focus-visible { background: var(--bg3); }
.seg:hover { filter: brightness(1.12); transform: translateY(var(--hover-lift)); }
.seg:active { transform: scale(0.97); }

/* crit 段光晕 + 呼吸（动效③）；glow 属于 crit 级状态（critical/offline，见 isCritGrade） */
.seg-crit { box-shadow: inset 0 0 0 1px rgba(2, 6, 12, 0.35); }
.seg-crit::after {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: var(--r-pill);
  box-shadow: 0 0 14px 1px var(--seg-c);
  animation: fs-breathe 2s ease-in-out infinite;
  pointer-events: none;
}
@keyframes fs-breathe { 50% { opacity: .4; } }

.seg-label {
  position: absolute;
  left: 6px;
  top: 50%;
  transform: translateY(-50%);
  font-size: var(--fs-meta);
  font-weight: 600;
  letter-spacing: .08em;
  text-transform: uppercase;
  color: var(--bg0);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: calc(100% - 12px);
  line-height: 1.2;
}

/* dark-bg states (unknown family) can't carry a --bg0 label */
.seg-dim .seg-label { color: var(--tx); }

/* breakpoint: tablet→stack (project-wide 899.98px; phone grid = 699.98px,
   detail-tab side rail = 1099.98px; do not invent new widths) */
@media (max-width: 899.98px) {
  .spec-wrap { min-height: 52px; border-radius: var(--r-lg); padding: 4px; }
  .seg { min-width: 72px; min-height: 44px; flex-grow: 1; }
  .seg-label { position: static; display: block; max-width: 100%; padding: 0 6px;
    overflow: hidden; text-align: center; text-overflow: ellipsis; }
}
</style>

<style>
/* Tooltip content needs to live outside the scoped boundary (ported to body by
   TooltipPortal) — global block, theme colors only. */
/* popper surface: OPAQUE base — backdrop-filter inside a transformed popper
   fails to composite on some GPU drivers and renders fully transparent */
.spec-tip {
  z-index: 60;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px 12px;
  background: var(--bg1);
  border: 1px solid var(--line-2);
  border-radius: var(--r-m);
  box-shadow: var(--shadow-md);
  font-size: var(--fs-body);
  color: var(--tx);
  max-width: 260px;
  /* opacity-only entrance: reka poppers position via inline transform — a CSS
     transform here would override it and make the tip jump around the page */
  animation: tip-in var(--dur-1) var(--ease-out);
}
@keyframes tip-in {
  from { opacity: 0; }
  to { opacity: 1; }
}
@keyframes tip-out {
  from { opacity: 1; }
  to { opacity: 0; }
}
.spec-tip[data-state="closed"] { animation: tip-out var(--dur-1) var(--ease-out) forwards; }
.spec-tip-name { color: var(--tx-hi); font-weight: 600; }
.spec-tip-line { font-size: var(--fs-meta); color: var(--tx); font-family: var(--font-mono); }
</style>
